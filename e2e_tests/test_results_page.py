"""
Tests for the teachers' "All results" page.

The page is built by exercise/static/exercise/results_staff.js: the points are fetched from
the points API of the course and put into a DataTable, whose options either request the data
again ("Include unofficial points", "Include unconfirmed points", "Ignore last submission
grading mode") or filter the rows that are already loaded ("Show only students with
submissions", the search box).  Both kinds of options must leave the table showing exactly
the points of the data that the options ask for, and the summary rows must describe the
students that are actually shown.

The tests do not know the content of the course, so every expectation is computed from the
API responses that the page itself requests.  Only the points of the table are compared with
the points of the API, never with points given in the tests, because the exercises of the
default course and their points are maintained in another repository.
"""
import time
from typing import Any, Dict, List, Optional

import pytest
from playwright.sync_api import Page, Route

from e2e_tests.helpers import login, logout, navigate_to_default_course


SITE_ROOT = "http://localhost:8010"
FRONT_PAGE = f"{SITE_ROOT}/?hl=en"
RESULTS_PAGE_PATH = "/def/current/teachers/results/"
POINTS_URLS_SCRIPT = "script[data-points-url]"
SUMMARY_ROWS = "thead#table-heading tr.summaryitem"
# The stability of the table is checked by comparing samples of it with this delay
STABLE_SAMPLE_DELAY = 0.3
STABLE_SAMPLES = 3
# The handlers of the search boxes recalculate the summary rows after this delay
SUMMARY_UPDATE_DELAY = 1.0
# The answer of the first of two overlapping requests is delayed by this many seconds
OVERLAPPING_REQUEST_DELAY = 3
# The answer of the translation file of the table is delayed by this many seconds, so that
# the table can be caught while it is still being initialized
TRANSLATION_LOAD_DELAY = 2
# The translation file that DataTables fetches when the page is shown in Finnish
DATATABLES_TRANSLATION_URL = "**/cdn.datatables.net/plug-ins/*/i18n/*.json"
# A translation file of its own for the table, so that the test does not depend on the
# content delivery network answering
TRANSLATION_TEXTS = {
    "sEmptyTable": "No data available in table",
    "sZeroRecords": "No matching records found",
    "sInfo": "Showing _START_ to _END_ of _TOTAL_",
    "sInfoEmpty": "Showing 0 to 0 of 0",
    "sSearch": "Search:",
    "sLengthMenu": "Show _MENU_ entries",
    "oPaginate": {"sFirst": "First", "sLast": "Last", "sNext": "Next", "sPrevious": "Previous"},
}


def _remove_debug_toolbar(page: Page) -> None:
    """The toolbar of the development environment covers the controls of the page"""
    page.evaluate(
        """() => { const t = document.getElementById('djDebug'); if (t) t.remove(); }""")


@pytest.fixture(autouse=True)
def debug_toolbar_out_of_the_way(page: Page):
    """
    The toolbar that the development environment adds to every page covers the buttons of
    the pages, so it is removed whenever a page has been loaded. The toolbar does not exist
    if the environment is not in the debug mode, and then this does nothing.
    """
    def remove_toolbar(loaded_page: Page) -> None:
        try:
            _remove_debug_toolbar(loaded_page)
        except Exception: # pylint: disable=broad-exception-caught
            pass # the page was already navigated away from
    page.on("load", remove_toolbar)
    yield


def _open_results_page(page: Page, language: str = "en") -> Dict[str, str]:
    """
    Open the results page of the default course as a teacher and return the urls of the
    points API that the page uses.

    The page is opened in English unless another language is asked for. The language matters
    for more than the texts of the page: in another language, DataTables fetches a translation
    file of its own before the table is ready.
    """
    page.goto(FRONT_PAGE)
    _remove_debug_toolbar(page)
    if page.get_by_test_id("user-menu").is_visible():
        logout(page)
    login(page, "teacher", "teacher")
    if language == "en":
        navigate_to_default_course(page)
        page.get_by_role("link", name="All results").click()
    else:
        # The menus of the course are translated, so the results page is opened by its
        # address instead of by the text of a menu item
        page.goto(f"{SITE_ROOT}{RESULTS_PAGE_PATH}?hl={language}")
    _remove_debug_toolbar(page)
    page.wait_for_function(
        """() => window.jQuery && $.fn.dataTable
            && $.fn.dataTable.isDataTable('#table-points')""",
        timeout=90000,
    )
    urls = page.evaluate(
        f"""() => {{ const script = document.querySelector('{POINTS_URLS_SCRIPT}');
            return {{results: script.dataset.pointsUrl, best: script.dataset.pointsBestUrl}}; }}"""
    )
    assert urls["best"] and urls["results"]
    return urls


def _api_rows(page: Page, urls: Dict[str, str], unofficial: bool = False,
        unconfirmed: bool = False, ignore_last_mode: bool = True) -> List[Dict[str, Any]]:
    """The rows of the points API that the options of the page now ask for"""
    url = urls["best"] if ignore_last_mode else urls["results"]
    url += "?format=json"
    if unofficial:
        url += "&show_unofficial=true"
    if unconfirmed:
        url += "&show_unconfirmed=true"
    return page.evaluate(
        """async (url) => {
            const response = await fetch(url, {credentials: 'same-origin'});
            if (!response.ok) throw new Error(url + ' returned ' + response.status);
            return response.json();
        }""",
        url,
    )


def _table_rows(page: Page, only_visible: bool = True) -> List[Dict[str, Any]]:
    """The rows of the points table, as the DataTable has them"""
    selector = "{filter: 'applied'}" if only_visible else "{page: 'all'}"
    return page.evaluate(
        f"""() => $('#table-points').DataTable().rows({selector}).data().toArray()"""
    )


def _summary_rows(page: Page) -> Dict[str, List[str]]:
    """The cells of the visible summary rows, keyed by the title of the row"""
    return {
        cells[0]: cells[1:]
        for cells in page.evaluate(
            f"""() => Array.from(document.querySelectorAll('{SUMMARY_ROWS}')).map(
                (row) => Array.from(row.querySelectorAll('th,td')).map(
                    (cell) => cell.textContent.trim()))"""
        )
    }


def _table_sample(page: Page) -> Any:
    return page.evaluate(
        """() => {
            if (!window.jQuery || !$.fn.dataTable.isDataTable('#table-points')) return null;
            const rows = $('#table-points').DataTable().rows({filter: 'applied'}).data().toArray();
            const summaries = Array.from(
                document.querySelectorAll('thead#table-heading tr.summaryitem')).map(
                (row) => Array.from(row.querySelectorAll('th,td')).map(
                    (cell) => cell.textContent.trim()).join('|'));
            return [rows.length, rows.map((r) => [r.UserID, r.Count || 0, r.Total || 0]),
                summaries];
        }"""
    )


def _stable_sample(page: Page, times: int, timeout: float) -> Any:
    """A sample of the table that did not change in the given number of polls"""
    deadline = time.monotonic() + timeout
    previous = None
    same = 0
    while time.monotonic() < deadline:
        time.sleep(STABLE_SAMPLE_DELAY)
        current = _table_sample(page)
        same = same + 1 if current is not None and current == previous else 0
        if same >= times:
            return current
        previous = current
    return None


def _wait_for_stable_table(page: Page, timeout: float = 90.0) -> None:
    """
    Wait until the table stops changing, that is, the last load has rebuilt it. The summary
    rows are recalculated after a short delay of their own, so the sample is required to be
    stable both right away and once more after that delay has surely passed.
    """
    stable = _stable_sample(page, STABLE_SAMPLES, timeout / 2)
    if stable is None:
        raise AssertionError("the points table did not settle")
    time.sleep(SUMMARY_UPDATE_DELAY)
    if _stable_sample(page, 1, timeout / 2) != stable:
        raise AssertionError("the points table was still changing")


def _assert_rows_are_the_points_of_the_api(
        table_rows: List[Dict[str, Any]], api_rows: List[Dict[str, Any]]) -> None:
    """Every student of the API is in the table with exactly the points of the API"""
    by_user = {row["UserID"]: row for row in table_rows}
    assert len(by_user) == len(table_rows), "a student appears in the table twice"
    assert set(by_user) == {row["UserID"] for row in api_rows}
    for expected in api_rows:
        row = by_user[expected["UserID"]]
        for key, value in expected.items():
            # A missing point of the table is a zero of its own, but only for the exercises
            # that the student did not answer at all, and those are not in the API row
            assert row.get(key, 0 if isinstance(value, int) else None) == value, (
                f"{expected['UserID']} and {key}: the table has {row.get(key)}"
                f" but the API has {value}")


def test_points_table_shows_the_points_of_the_api(page: Page) -> None:
    urls = _open_results_page(page)
    _wait_for_stable_table(page)
    _assert_rows_are_the_points_of_the_api(_table_rows(page), _api_rows(page, urls))


@pytest.mark.parametrize("unofficial,unconfirmed", [(True, False), (False, True), (True, True)])
def test_point_options_request_the_points_they_describe(
        page: Page, unofficial: bool, unconfirmed: bool) -> None:
    urls = _open_results_page(page)
    _wait_for_stable_table(page)
    official = _api_rows(page, urls)
    for checkbox, enabled in (("input.unofficial-checkbox", unofficial),
            ("input.unconfirmed-checkbox", unconfirmed)):
        if enabled:
            page.locator(checkbox).check(force=True)
    _wait_for_stable_table(page)
    requested = _api_rows(page, urls, unofficial=unofficial, unconfirmed=unconfirmed)
    _assert_rows_are_the_points_of_the_api(_table_rows(page), requested)
    if _points_of(official) != _points_of(requested):
        # The points of the course really contain answers that the option hides, so the
        # table would not match the points of the API if the option had been ignored
        assert _points_of(_table_rows(page)) != _points_of(official)


def _points_of(rows: List[Dict[str, Any]]) -> Dict[int, Dict[str, Any]]:
    """The points of the rows of either the table or the API, without the identities"""
    return {
        row["UserID"]: {
            key: value for key, value in row.items()
            if isinstance(value, int) and (key in ("Count", "Total")
                or key.endswith(" Count") or key.endswith(" Total"))
        }
        for row in rows
    }


def test_only_students_with_submissions_are_shown(page: Page) -> None:
    _open_results_page(page)
    _wait_for_stable_table(page)
    everyone = {row["UserID"]: row for row in _table_rows(page, only_visible=False)}
    with_submissions = {
        user_id for user_id, row in everyone.items() if (row.get("Count") or 0) > 0
    }
    checkbox = page.locator("input.withsubs-checkbox")
    checkbox.check(force=True)
    _wait_for_stable_table(page)
    assert {row["UserID"] for row in _table_rows(page)} == with_submissions
    checkbox.uncheck(force=True)
    _wait_for_stable_table(page)
    assert {row["UserID"] for row in _table_rows(page)} == set(everyone)


def _search_box(page: Page) -> Any:
    """The global search box that DataTables generated for the table"""
    return page.locator(
        "#table-points_wrapper .dt-search input, #table-points_wrapper .dataTables_filter input"
    ).first


def test_searching_and_then_changing_an_option_keeps_the_table(page: Page) -> None:
    """
    The summary rows of the global search box are recalculated by a debounced call, which may
    fire after an option of the page has already destroyed the table. The call must then be
    forgotten instead of redrawing the table that no longer exists: doing that threw an
    exception inside DataTables and left the page with a table without any students.

    The points of the table are what is asserted, because an exception in the middle of
    DataTables leaves the table empty instead of merely wrong.
    """
    urls = _open_results_page(page)
    _wait_for_stable_table(page)
    page.locator("#summary-all").check(force=True)
    _wait_for_stable_table(page)
    rows = _api_rows(page, urls)
    term = _unique_search_term(rows)

    # The option is clicked while the recalculation of the search is still debounced, so
    # that the table of the search is destroyed before the recalculation is made
    _search_box(page).fill(term)
    page.locator("input.unofficial-checkbox").check(force=True)
    _wait_for_stable_table(page)

    table_rows = _table_rows(page)
    assert table_rows, "the table lost all of its students"
    _assert_rows_are_the_points_of_the_api(table_rows, _api_rows(page, urls, unofficial=True))

    # The search box was rebuilt with the table, so searching again must work and the summary
    # rows must describe the students that are shown. A table that was redrawn after being
    # destroyed cannot do this any more, not even after a search of its own.
    _search_box(page).fill(term)
    _wait_for_stable_table(page)
    texts = {row["UserID"]: _searchable_text(row) for row in rows}
    matching = [row for row in rows if _matches(row, term, texts[row["UserID"]])]
    assert matching, f"the search for {term} should match a student"
    assert {row["UserID"] for row in _table_rows(page)} == {
        row["UserID"] for row in matching}
    assert _summary_value(_summary_rows(page), "Total submissions") == sum(
        row.get("Count", 0) for row in matching)


def test_resetting_the_filters_removes_the_submissions_filter(page: Page) -> None:
    """
    "Reset filters" unticks the "Show only students with submissions" checkbox, but it is
    ticking and unticking the checkbox that adds and removes the search filter hiding the
    students without submissions. Unticking it without running its handler left the filter
    behind, so those students stayed hidden although the checkbox now looked unused.
    """
    urls = _open_results_page(page)
    _wait_for_stable_table(page)
    everyone = _table_rows(page, only_visible=False)
    hidden_without_submissions = {
        row["UserID"] for row in everyone if not (row.get("Count") or 0)}
    assert hidden_without_submissions, "every student has submissions in this course"
    everyone = {row["UserID"] for row in everyone}

    checkbox = page.locator("input.withsubs-checkbox")
    checkbox.check(force=True)
    _wait_for_stable_table(page)
    assert {row["UserID"] for row in _table_rows(page)} == (
        everyone - hidden_without_submissions)

    page.get_by_role("button", name="Reset filters").click()
    _wait_for_stable_table(page)
    assert not checkbox.is_checked()
    # The students without submissions are shown again
    assert {row["UserID"] for row in _table_rows(page)} == everyone
    _assert_rows_are_the_points_of_the_api(_table_rows(page), _api_rows(page, urls))


def test_the_submissions_filter_can_be_turned_off_after_reloading_the_data(
        page: Page) -> None:
    """
    The search filters of DataTables are shared by all of its tables and stay in place when a
    table is destroyed, so reloading the points adds the filters of the page once more. The
    "Show only students with submissions" filter used to be removed by taking the last filter
    of the shared list, which after a reload was not the filter of the option at all: the
    option then kept the students without submissions hidden although it had been turned off.

    The handlers of the options are bound once per reload for the same reason. Each of their
    copies adds a filter of its own when the option is ticked, and turning the option off has
    to remove all of them.
    """
    _open_results_page(page)
    _wait_for_stable_table(page)
    everyone = _table_rows(page, only_visible=False)
    with_submissions = {row["UserID"] for row in everyone if (row.get("Count") or 0) > 0}
    everyone = {row["UserID"] for row in everyone}
    assert with_submissions != everyone, "every student has submissions in this course"

    # The data is reloaded a few times before the option is used, so that the filters of the
    # page have been added once more each time
    unofficial = page.locator("input.unofficial-checkbox")
    for _ in range(3):
        unofficial.check(force=True)
        _wait_for_stable_table(page)
        unofficial.uncheck(force=True)
        _wait_for_stable_table(page)

    checkbox = page.locator("input.withsubs-checkbox")
    checkbox.check(force=True)
    _wait_for_stable_table(page)
    assert {row["UserID"] for row in _table_rows(page)} == with_submissions

    checkbox.uncheck(force=True)
    _wait_for_stable_table(page)
    assert {row["UserID"] for row in _table_rows(page)} == everyone, (
        "the students without submissions stayed hidden after the option was turned off")


def test_summary_rows_describe_the_students_that_are_shown(page: Page) -> None:
    urls = _open_results_page(page)
    _wait_for_stable_table(page)
    page.locator("#summary-all").check(force=True)
    _wait_for_stable_table(page)
    rows = _api_rows(page, urls)
    total_submissions = sum(row.get("Count", 0) for row in rows)
    students_with_submissions = sum(1 for row in rows if (row.get("Count") or 0) > 0)
    before = _summary_rows(page)
    assert _summary_value(before, "Total submissions") == total_submissions
    assert _summary_value(before, "Students with submissions") == students_with_submissions

    # A word that appears in the name of exactly one student and nowhere else in the table
    term = _unique_search_term(rows)
    page.locator(".dt-search input").fill(term)
    _wait_for_stable_table(page)
    texts = {row["UserID"]: _searchable_text(row) for row in rows}
    matching = [row for row in rows if _matches(row, term, texts[row["UserID"]])]
    assert matching, f"the search for {term} should match a student"
    visible = _table_rows(page)
    assert {row["UserID"] for row in visible} == {row["UserID"] for row in matching}
    during = _summary_rows(page)
    assert _summary_value(during, "Total submissions") == sum(
        row.get("Count", 0) for row in matching)
    assert _summary_value(during, "Students with submissions") == sum(
        1 for row in matching if (row.get("Count") or 0) > 0)

    # Clearing the search must restore the summary rows of all the students
    page.locator(".dt-search input").fill("")
    _wait_for_stable_table(page)
    assert _summary_rows(page) == before


def _summary_value(summary_rows: Dict[str, List[str]], title: str) -> int:
    """
    The total of a summary row. The row begins with the cells of the student columns that
    have no summary of their own, and the total of all of them follows them.
    """
    cells = summary_rows[title]
    return int(cells[2])


def _searchable_text(row: Dict[str, Any]) -> str:
    """The text of a row, as much as the search box of the table looks at it"""
    return " ".join(str(value) for value in row.values()).lower()


def _matches(row: Dict[str, Any], term: str, text: Optional[str] = None) -> bool:
    if text is None:
        text = _searchable_text(row)
    return term.lower() in text


def _unique_search_term(rows: List[Dict[str, Any]]) -> str:
    """The name of a student that no other row of the table contains"""
    texts = {row["UserID"]: _searchable_text(row) for row in rows}
    for row in rows:
        name = str(row.get("Name", "")).strip()
        if len(name) > 3 and sum(
                1 for other in rows if _matches(other, name, texts[other["UserID"]])) == 1:
            return name
    raise AssertionError("the course has no name that could be searched for uniquely")


def test_reloading_the_points_twice_does_not_leave_the_table_empty(page: Page) -> None:
    """
    Both of the options that reload the data were clicked one after another while the first
    request was still running. The result of the superseded request must then be discarded
    instead of rebuilding the table with the points that the options no longer ask for.

    The page of the development environment also throws an unrelated TypeError inside the
    row callback of the table now and then, both before and after the guards of this test,
    so the JavaScript errors of the page are not asserted; the points of the table are.
    """
    urls = _open_results_page(page)
    _wait_for_stable_table(page)
    errors: List[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    delays = {"left": 1}

    def delay_the_first_request(route: Route) -> None:
        if "show_unofficial=true" in route.request.url and delays["left"] > 0:
            delays["left"] -= 1
            time.sleep(OVERLAPPING_REQUEST_DELAY)
        route.continue_()

    page.route("**/bestresultsdata*", delay_the_first_request)
    page.locator("input.unofficial-checkbox").check(force=True)
    page.locator("input.unconfirmed-checkbox").check(force=True)
    _wait_for_stable_table(page)

    # The table must show the points that the last of the loads asked for. Without the
    # guards of results_staff.js, the table was left without any students at all here.
    rows = _table_rows(page)
    assert rows, "the table lost all of its students"
    _assert_rows_are_the_points_of_the_api(rows, _api_rows(
        page, urls, unofficial=True, unconfirmed=True))
    # The superseded load used to destroy the widgets of the table a second time, which
    # threw an exception and left the page without a table
    assert [error for error in errors if "multiselect" in error.lower()] == []


def test_unofficial_points_can_be_asked_for_more_than_once(page: Page) -> None:
    """
    The tooltip of the "Include unofficial points" option used to warn that the option must
    not be pressed more than once, because the points of the table then kept being the
    unofficial ones even after the option was turned off.  The points of the table are here
    compared to the points of the API after every press of the option.
    """
    urls = _open_results_page(page)
    _wait_for_stable_table(page)
    checkbox = page.locator("input.unofficial-checkbox")
    # The option is pressed on and off twice, and the points are checked after every press
    for _ in range(2):
        checkbox.check(force=True)
        _wait_for_stable_table(page)
        _assert_rows_are_the_points_of_the_api(
            _table_rows(page), _api_rows(page, urls, unofficial=True))
        checkbox.uncheck(force=True)
        _wait_for_stable_table(page)
        _assert_rows_are_the_points_of_the_api(_table_rows(page), _api_rows(page, urls))
    assert not checkbox.is_checked()

    # The presses are then repeated as quickly as a teacher may press them, so that the
    # loads of the options overlap. The table must end up with the points of the last press
    # of the option, which turned the unofficial points off.
    checkbox.check(force=True)
    page.wait_for_timeout(100)
    checkbox.uncheck(force=True)
    _wait_for_stable_table(page)
    _assert_rows_are_the_points_of_the_api(_table_rows(page), _api_rows(page, urls))
