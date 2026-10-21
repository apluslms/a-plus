import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from playwright.sync_api import Locator, Page, expect

from e2e_tests.helpers import login, navigate_to_default_course


def _open_module_editor(page: Page, module_name: str) -> None:
    navigate_to_default_course(page)
    page.get_by_role("link", name="Edit course").click()
    edit_button = page.get_by_role("button", name="Edit module", exact=True)
    page.get_by_role("row").filter(has_text=module_name).filter(has=edit_button).get_by_role(
        "button", name="Edit module", exact=True,
    ).click()


@pytest.fixture
def bonus_editor(new_context):
    editor = new_context().new_page()
    login(editor, "teacher", "teacher")
    _open_module_editor(editor, "Questionnaires")
    edit_url = editor.url
    original_settings = editor.locator("#id_early_submission_bonus_in_use").evaluate(
        """checkbox => {
            const form = checkbox.form;
            const data = Object.fromEntries(new FormData(form));
            for (const name of [
                "early_submission_deadline", "early_submission_bonus", "early_bonus_decay_steps",
                "late_submission_deadline", "late_submission_penalty",
            ]) {
                data[name] = form.elements.namedItem(name).value;
            }
            return data;
        }"""
    )
    yield editor
    # Restore even the inactive values, which the browser does not submit.
    # Other browser tests use the same course module.
    restored = editor.request.post(
        edit_url, form=original_settings, headers={"Referer": edit_url}, max_redirects=0,
    )
    assert restored.status == 302, f"Could not restore the module settings: HTTP {restored.status}"


def _fill_bonus_schedule(
    editor: Page, opening: datetime, cutoff: datetime, closing: datetime, *, steps: int,
) -> None:
    editor.locator("#id_reading_opening_in_use").uncheck()
    editor.locator("#id_late_submissions_allowed").uncheck()
    editor.locator("#id_early_submission_bonus_in_use").check()
    editor.locator("#id_opening_time").fill(opening.isoformat(timespec="minutes"))
    editor.locator("#id_early_submission_deadline").fill(cutoff.isoformat(timespec="minutes"))
    editor.locator("#id_closing_time").fill(closing.isoformat(timespec="minutes"))
    editor.locator("#id_early_submission_bonus").fill("0.4")
    editor.locator("#id_early_bonus_decay_steps").fill(str(steps))


def _save_and_reopen(editor: Page, model: str = "module") -> None:
    edit_url = editor.url
    editor.get_by_role("button", name="Save", exact=True).click()
    expect(editor.locator(".site-message")).to_contain_text(f"The {model} was saved successfully.")
    editor.goto(edit_url)


def _local_noon_today(editor: Page) -> datetime:
    time_zone = editor.locator("#module-schedule-charts").get_attribute("data-time-zone")
    assert time_zone
    # Noon avoids ambiguous local times when the clocks change.
    return datetime.now(ZoneInfo(time_zone)).replace(hour=12, minute=0, second=0, microsecond=0, tzinfo=None)


def _schedule_bonus_for_today(editor: Page, cutoff_offset: int, steps: int) -> None:
    # Wide windows keep the current tier and rounded grade stable during the test.
    noon = _local_noon_today(editor)
    _fill_bonus_schedule(
        editor, noon - timedelta(days=20), noon + timedelta(days=cutoff_offset),
        noon + timedelta(days=10), steps=steps,
    )
    _save_and_reopen(editor)


def _open_questionnaire(page: Page) -> Locator:
    navigate_to_default_course(page)
    page.get_by_role("link", name="5.1 Creating questionnaire exercises").first.click()
    return page.locator("#chapter-exercise-3")


def _submit_answers(exercise: Locator, second_answer: str = "aoi") -> None:
    exercise.get_by_role("textbox", name="Question 1").fill("anothertest")
    exercise.get_by_role("textbox", name="Question 2").fill(second_answer)
    exercise.get_by_role("button", name="Submit", exact=True).click()


def _inspect_submission(teacher: Page, student_link: Locator) -> Locator:
    submission_link = student_link.get_attribute("href")
    assert submission_link and submission_link.endswith("/plain/")
    submission_id = submission_link.removesuffix("/plain/").rsplit("/", 1)[-1]
    teacher_exercise = _open_questionnaire(teacher)
    teacher_exercise.get_by_role("button", name="View all submissions").click()
    teacher.locator(f"#submission-{submission_id}").get_by_role("link", name="Inspect").click()
    return teacher.locator(".assessment-panel")


def _manual_assessment(assessment: Locator) -> Locator:
    assessment.get_by_role("button", name="Assess manually").click()
    return assessment.locator("form.assessment-bar")


def _approve_submission(teacher: Page, assessment: Locator) -> None:
    assessment.get_by_role("button", name="Approve submission", exact=True).click()
    teacher.get_by_role("button", name="Approve this submission", exact=True).click()
    expect(teacher.locator(".site-message")).to_contain_text("The submission was successfully approved.")


@pytest.fixture
def one_official_attempt(bonus_editor: Page):
    editor = bonus_editor
    navigate_to_default_course(editor)
    editor.get_by_role("link", name="Edit course").click()
    content_url = editor.url
    category_row = editor.get_by_role("row").filter(has=editor.get_by_role("cell", name="questionnaire", exact=True))
    category_row.get_by_role("link", name="Edit category", exact=True).click()
    category_url = editor.url
    allow_unofficial = editor.locator("#id_accept_unofficial_submits")
    originally_allowed = allow_unofficial.is_checked()
    try:
        allow_unofficial.check()
        _save_and_reopen(editor, "category")
        editor.goto(content_url)
        exercise_row = editor.get_by_role("row").filter(has_text="Questionnaire with modifiers")
        exercise_row.get_by_role("button", name="Edit assignment", exact=True).click()
        exercise_url = editor.url
        max_submissions = editor.get_by_placeholder("Max submissions", exact=True)
        original_max = max_submissions.input_value()
        try:
            max_submissions.fill("1")
            _save_and_reopen(editor, "learning object")
            yield
        finally:
            editor.goto(exercise_url)
            max_submissions.fill(original_max)
            _save_and_reopen(editor, "learning object")
    finally:
        editor.goto(category_url)
        allow_unofficial.set_checked(originally_allowed)
        _save_and_reopen(editor, "category")


def test_teacher_previews_saves_and_disables_the_bonus(bonus_editor: Page):
    enabled = bonus_editor.locator("#id_early_submission_bonus_in_use")
    amount = bonus_editor.locator("#id_early_submission_bonus")
    steps = bonus_editor.locator("#id_early_bonus_decay_steps")
    deadline = bonus_editor.locator("#id_early_submission_deadline")
    points_chart = bonus_editor.get_by_role("img", name="Points by submission time")
    enabled.uncheck()
    expect(amount).to_be_disabled()
    expect(amount).to_be_hidden()

    opening = datetime(2030, 1, 10, 12)
    cutoff = opening + timedelta(days=1)
    _fill_bonus_schedule(bonus_editor, opening, cutoff, opening + timedelta(days=5), steps=4)
    expect(points_chart.get_by_text("+40%", exact=True)).to_be_visible()
    curve = points_chart.locator(":scope > path[fill='none']")
    stepped_curve = curve.get_attribute("d")
    assert stepped_curve
    steps.hover()
    tooltip = bonus_editor.get_by_role("tooltip")
    expect(tooltip).to_contain_text("drops to 30%")
    steps.fill("0")
    expect(curve).not_to_have_attribute("d", stepped_curve)
    steps.hover()
    expect(tooltip).to_contain_text("decreases continuously")

    _save_and_reopen(bonus_editor)
    expect(enabled).to_be_checked()
    expect(amount).to_have_value("0.4")
    expect(steps).to_have_value("0")
    assert datetime.fromisoformat(deadline.input_value()) == cutoff

    enabled.uncheck()
    expect(deadline).to_be_disabled()
    expect(points_chart.get_by_text("+40%", exact=True)).to_have_count(0)
    _save_and_reopen(bonus_editor)
    expect(enabled).not_to_be_checked()
    enabled.check()
    expect(amount).to_have_value("0.4")
    expect(steps).to_have_value("0")
    assert datetime.fromisoformat(deadline.input_value()) == cutoff


def test_teacher_cannot_save_a_cutoff_at_the_module_deadline(bonus_editor: Page):
    opening = datetime(2030, 1, 10, 12)
    closing = opening + timedelta(days=2)
    _fill_bonus_schedule(bonus_editor, opening, closing, closing, steps=1)
    message = "The early submission deadline must be earlier than the closing time."
    expect(bonus_editor.locator("#module-schedule-points")).to_contain_text(message)

    edit_url = bonus_editor.url
    with bonus_editor.expect_response(
        lambda response: response.url == edit_url and response.request.method == "POST"
    ) as save:
        bonus_editor.get_by_role("button", name="Save", exact=True).click()

    assert save.value.status == 200
    expect(bonus_editor.locator("#id_early_submission_deadline")).to_have_class(re.compile(r"\bis-invalid\b"))
    expect(bonus_editor.locator(".site-message")).not_to_contain_text("The module was saved successfully.")


def test_teacher_copies_and_shifts_a_bonus_schedule(bonus_editor: Page):
    opening = datetime(2030, 1, 10, 12)
    cutoff = opening + timedelta(days=1)
    closing = opening + timedelta(days=4)
    _fill_bonus_schedule(bonus_editor, opening, cutoff, closing, steps=3)
    _save_and_reopen(bonus_editor)

    _open_module_editor(bonus_editor, "Programming exercises")
    bonus_editor.get_by_label("Copy schedule from another module:").select_option(label="5. Questionnaires")
    bonus_editor.get_by_role("button", name="Copy the schedule of the selected module").click()
    expect(bonus_editor.locator("#id_early_submission_bonus_in_use")).to_be_checked()
    expect(bonus_editor.locator("#id_early_submission_bonus")).to_have_value("0.4")
    expect(bonus_editor.locator("#id_early_bonus_decay_steps")).to_have_value("3")

    opening_input = bonus_editor.locator("#id_opening_time")
    cutoff_input = bonus_editor.locator("#id_early_submission_deadline")
    closing_input = bonus_editor.locator("#id_closing_time")
    assert datetime.fromisoformat(opening_input.input_value()) == opening
    assert datetime.fromisoformat(cutoff_input.input_value()) == cutoff
    assert datetime.fromisoformat(closing_input.input_value()) == closing

    bonus_editor.get_by_role("button", name="Move all dates one day later").click()
    assert datetime.fromisoformat(opening_input.input_value()) == opening + timedelta(days=1)
    assert datetime.fromisoformat(cutoff_input.input_value()) == cutoff + timedelta(days=1)
    assert datetime.fromisoformat(closing_input.input_value()) == closing + timedelta(days=1)
    points_chart = bonus_editor.get_by_role("img", name="Points by submission time")
    expect(points_chart.get_by_text("+40%", exact=True)).to_be_visible()


def test_bonus_schedule_flags_a_dst_overlap_on_a_narrow_screen(bonus_editor: Page):
    charts = bonus_editor.locator("#module-schedule-charts")
    if charts.get_attribute("data-time-zone") != "Europe/Helsinki":
        pytest.skip("This schedule crosses the Helsinki autumn clock change.")
    bonus_editor.set_viewport_size({"width": 320, "height": 800})
    _fill_bonus_schedule(
        bonus_editor, datetime(2026, 10, 23, 12), datetime(2026, 10, 24, 3, 30),
        datetime(2026, 10, 26, 12), steps=2,
    )
    for chart_id in ("#module-schedule-timeline", "#module-schedule-points"):
        chart = bonus_editor.locator(chart_id)
        expect(chart.get_by_role("img")).to_be_visible()
        expect(chart).to_have_css("overflow-x", "auto")
        assert chart.evaluate("(chart) => chart.scrollWidth > chart.clientWidth")

    bonus_editor.get_by_role("button", name="Move all dates one day later").click()
    cutoff = bonus_editor.locator("#id_early_submission_deadline")
    assert datetime.fromisoformat(cutoff.input_value()) == datetime(2026, 10, 25, 3, 30)
    expect(cutoff).to_have_js_property(
        "validationMessage",
        "This local time is ambiguous or does not exist due to a clock change. Choose a different time.",
    )
    cutoff.fill("2026-10-25T04:30")
    expect(cutoff).to_have_js_property("validationMessage", "")


@pytest.mark.parametrize(
    ("student", "schedule", "expected"),
    [
        pytest.param("student490", (1, 1), ("40% more points", 14), id="full-bonus"),
        pytest.param("student491", (-2, 4), (r"Current early submission bonus: 30[,.]0%", 13), id="stepped-decay"),
        pytest.param("student492", (-10, 0), ("It will decay linearly to 0%", 12), id="linear-decay"),
        pytest.param("student493", (-1, 1), (None, 10), id="after-cutoff"),
    ],
)
def test_student_sees_and_earns_the_bonus_for_the_current_tier(
    page: Page, bonus_editor: Page, student: str, schedule: tuple[int, int], expected: tuple[str | None, int],
):
    cutoff_offset, steps = schedule
    notice_pattern, points = expected
    _schedule_bonus_for_today(bonus_editor, cutoff_offset, steps)

    login(page, student, student)
    exercise = _open_questionnaire(page)
    submissions = exercise.get_by_role("button", name=re.compile(r"^My submissions"))
    expect(submissions).to_have_accessible_name("My submissions 0 / 5")
    notice_element = exercise.locator(".exercise-nav-info").filter(
        has_text=re.compile(r"early (submission )?bonus", re.IGNORECASE)
    )
    if notice_pattern is None:
        expect(notice_element).to_have_count(0)
    else:
        expect(notice_element).to_contain_text(re.compile(notice_pattern))

    _submit_answers(exercise)
    expect(submissions).to_have_accessible_name("My submissions 1 / 5")

    page.reload()
    expect(exercise.get_by_role("button", name=f"Points {points} / 10", exact=True)).to_be_visible()
    submissions.click()
    recorded_grade = exercise.locator(".exercise-nav .dropdown-menu").get_by_text(f"{points} / 10", exact=True)
    expect(recorded_grade).to_be_visible()


def test_teacher_regrades_a_submission_using_its_original_bonus(page: Page, bonus_editor: Page):
    _schedule_bonus_for_today(bonus_editor, cutoff_offset=1, steps=1)
    login(page, "student494", "student494")
    exercise = _open_questionnaire(page)
    _submit_answers(exercise)
    bonus_grade = exercise.get_by_role("button", name="Points 14 / 10", exact=True)
    expect(bonus_grade).to_be_visible()
    bonus_editor.locator("#id_early_submission_bonus_in_use").uncheck()
    _save_and_reopen(bonus_editor)
    review = _manual_assessment(_inspect_submission(bonus_editor, bonus_grade))
    expect(review.get_by_role("img", name="This submission has a 40% early submission bonus.")).to_be_visible()
    points = review.get_by_placeholder("Points", exact=True)
    expect(points).to_have_value("10")
    points.fill("5")
    review.get_by_role("button", name="Submit", exact=True).click()
    expect(bonus_editor.locator(".site-message")).to_contain_text("The review was saved successfully")

    page.reload()
    expect(exercise.get_by_role("button", name="Points 7 / 10", exact=True)).to_be_visible()


def test_late_submission_gets_only_the_penalty_and_approval_does_not_add_a_bonus(page: Page, bonus_editor: Page):
    noon = _local_noon_today(bonus_editor)
    _fill_bonus_schedule(
        bonus_editor, noon - timedelta(days=5), noon - timedelta(days=2), noon - timedelta(days=1), steps=1,
    )
    bonus_editor.get_by_label("Late submissions allowed").check()
    bonus_editor.locator("#id_late_submission_deadline").fill((noon + timedelta(days=2)).isoformat(timespec="minutes"))
    bonus_editor.get_by_placeholder("Late submission penalty").fill("0.5")
    _save_and_reopen(bonus_editor)

    login(page, "student480", "student480")
    exercise = _open_questionnaire(page)
    expect(exercise.get_by_role("button", name="My submissions 0 / 5", exact=True)).to_be_visible()
    late_banner = exercise.locator(".exercise-nav-info").filter(has_text="Late submission deadline")
    expect(late_banner).to_contain_text("(-50%)")
    bonus_notice = exercise.locator(".exercise-nav-info").filter(has_text=re.compile("early submission bonus", re.I))
    expect(bonus_notice).to_have_count(0)
    _submit_answers(exercise)
    penalized = exercise.get_by_role("button", name="Points 5 / 10", exact=True)
    expect(penalized).to_be_visible()

    # The new schedule would grant a bonus if approval recalculated eligibility.
    _schedule_bonus_for_today(bonus_editor, cutoff_offset=1, steps=1)
    assessment = _inspect_submission(bonus_editor, penalized)
    _approve_submission(bonus_editor, assessment)

    page.reload()
    expect(exercise.get_by_role("button", name="Points 10 / 10", exact=True)).to_be_visible()
    expect(late_banner).to_have_count(0)


@pytest.mark.usefixtures("one_official_attempt")
def test_unofficial_submission_bonus_counts_only_after_approval(page: Page, bonus_editor: Page):
    _open_module_editor(bonus_editor, "Questionnaires")
    _schedule_bonus_for_today(bonus_editor, cutoff_offset=1, steps=1)

    login(page, "student481", "student481")
    exercise = _open_questionnaire(page)
    _submit_answers(exercise, second_answer="a")
    official_grade = exercise.get_by_role("button", name="Points 7 / 10", exact=True)
    expect(official_grade).to_be_visible()

    page.reload()
    _submit_answers(exercise)
    submissions = exercise.get_by_role("button", name=re.compile(r"^My submissions"))
    history = exercise.locator(".exercise-nav .dropdown-menu")
    unofficial = history.locator("a").filter(has_text="14 / 10")
    expect(unofficial).to_have_count(1)
    expect(submissions).to_have_accessible_name("My submissions 1 / 1")
    submissions.click()
    expect(unofficial).to_be_visible()
    expect(official_grade).to_be_visible()

    assessment = _inspect_submission(bonus_editor, unofficial)
    _approve_submission(bonus_editor, assessment)
    page.reload()
    expect(exercise.get_by_role("button", name="Points 14 / 10", exact=True)).to_be_visible()


def test_manual_assessment_can_make_a_lower_bonus_grade_final(page: Page, bonus_editor: Page):
    _schedule_bonus_for_today(bonus_editor, cutoff_offset=1, steps=1)
    login(page, "student482", "student482")
    exercise = _open_questionnaire(page)
    _submit_answers(exercise)
    high_grade = exercise.get_by_role("button", name="Points 14 / 10", exact=True)
    expect(high_grade).to_be_visible()

    page.reload()
    _submit_answers(exercise, second_answer="a")
    submissions = exercise.get_by_role("button", name="My submissions 2 / 5", exact=True)
    submissions.click()
    history = exercise.locator(".exercise-nav .dropdown-menu")
    partial_submission = history.get_by_role("link").filter(has_text="7 / 10")
    review = _manual_assessment(_inspect_submission(bonus_editor, partial_submission))
    points = review.get_by_placeholder("Points", exact=True)
    expect(points).to_have_value("5")
    points.fill("4")
    review.locator("#id_mark_as_final").check()
    review.get_by_role("button", name="Submit", exact=True).click()
    expect(bonus_editor.locator(".site-message")).to_contain_text("The review was saved successfully")

    page.reload()
    expect(exercise.get_by_role("button", name="Points 6 / 10", exact=True)).to_be_visible()
    submissions.click()
    expect(history.get_by_text("14 / 10", exact=True)).to_be_visible()


def test_batch_assessment_applies_the_early_bonus_to_each_student(bonus_editor: Page, new_context):
    _schedule_bonus_for_today(bonus_editor, cutoff_offset=1, steps=1)
    navigate_to_default_course(bonus_editor)
    bonus_editor.get_by_role("link", name="Participants").click()
    bonus_editor.locator("select.form-select.form-select-sm").select_option("-1")

    for student_id in ("11110483", "11110484"):
        student_link = bonus_editor.get_by_role("link", name=student_id, exact=True)
        bonus_editor.get_by_role("row").filter(has=student_link).get_by_role("checkbox").check()

    bonus_editor.get_by_role("button", name="Batch assess", exact=True).click()
    batch_form = bonus_editor.get_by_role("dialog", name="Batch assess", exact=True)
    exercise_picker = batch_form.locator("#batch-assess-category")
    option = exercise_picker.locator("option").filter(has_text="Questionnaire with modifiers")
    exercise_id = option.get_attribute("value")
    assert exercise_id
    exercise_picker.select_option(value=exercise_id)
    batch_form.locator("#batch-assess-value-display").fill("10")
    batch_form.get_by_role("button", name="Submit", exact=True).click()
    expect(bonus_editor.get_by_role("heading", name="Batch assessment successful")).to_be_visible()
    expect(bonus_editor.locator("#batch-assess-success-count")).to_have_text("2")

    # The teacher's confirmation shows the entered points, not the persisted bonus grades.
    for student in ("student483", "student484"):
        student_page = new_context().new_page()
        login(student_page, student, student)
        exercise = _open_questionnaire(student_page)
        expect(exercise.get_by_role("button", name="My submissions 1 / 5", exact=True)).to_be_visible()
        expect(exercise.get_by_role("button", name="Points 14 / 10", exact=True)).to_be_visible()


def test_automatic_regrading_replaces_the_manual_points_and_applies_the_bonus_once(page: Page, bonus_editor: Page):
    _schedule_bonus_for_today(bonus_editor, cutoff_offset=1, steps=1)
    login(page, "student485", "student485")
    exercise = _open_questionnaire(page)
    _submit_answers(exercise)
    graded = exercise.get_by_role("button", name="Points 14 / 10", exact=True)
    expect(graded).to_be_visible()

    assessment = _inspect_submission(bonus_editor, graded)
    review = _manual_assessment(assessment)
    review.get_by_placeholder("Points", exact=True).fill("5")
    review.get_by_role("button", name="Submit", exact=True).click()
    expect(bonus_editor.locator(".site-message")).to_contain_text("The review was saved successfully")
    page.reload()
    expect(exercise.get_by_role("button", name="Points 7 / 10", exact=True)).to_be_visible()

    assessment.get_by_role("button", name="Regrade automatically", exact=True).click()
    page.reload()
    expect(graded).to_be_visible()
    expect(exercise.get_by_role("button", name="My submissions 1 / 5", exact=True)).to_be_visible()
