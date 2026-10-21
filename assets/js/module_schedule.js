/**
 * Schedule visualization for the course module edit form.
 *
 * Renders two live d3 charts above the schedule fields:
 *  1. A general timeline of the module's main dates (reading opening time,
 *     assignment opening time, early submission deadline, module deadline and
 *     late submission deadline), drawn to scale, with a "now" marker.
 *  2. A points-over-time graph showing the early submission bonus plateau and
 *     its tapering steps, the normal 100% points level, and the late
 *     submission penalty plateau.
 *
 * Hides the early bonus / late penalty fields until their enabling
 * checkboxes are checked, and moves the decay steps input into the
 * bonus settings row.
 *
 * Requires the messages dictionary rendered by the template into a
 * <script type="application/json" id="module-schedule-messages"> element and
 * the chart containers rendered by the template. Without the step hours
 * input the script does nothing (i.e. it is inert on other model edit forms).
 */
(function () {
    'use strict';

    var IDS = {
        enabled: 'id_early_submission_bonus_in_use',
        earlyDeadline: 'id_early_submission_deadline',
        bonus: 'id_early_submission_bonus',
        decaySteps: 'id_early_bonus_decay_steps',
        opening: 'id_opening_time',
        readingOpening: 'id_reading_opening_time',
        closing: 'id_closing_time',
        lateAllowed: 'id_late_submissions_allowed',
        lateDeadline: 'id_late_submission_deadline',
        latePenalty: 'id_late_submission_penalty',
        readingEnabled: 'id_reading_opening_in_use',
        container: 'module-schedule-charts',
        timeline: 'module-schedule-timeline',
        points: 'module-schedule-points',
        messages: 'module-schedule-messages',
    };

    var HOUR_MS = 60 * 60 * 1000;
    // Shared plot margins so both charts use the identical x scale and the
    // timelines line up with each other.
    var PLOT_LEFT = 44;
    var PLOT_RIGHT = 16;
    // Keep the number of taper steps in the graph manageable.
    var MAX_GRAPH_STEPS = 48;

    var messages = {};
    var formDateTimeFormatter;
    var defaultDecaySteps = 1;
    var serverErrorInitialValues = {};
    var initialDateSnapshot = '';
    var decayTooltip;
    var decayTooltipText;

    function getMessages() {
        var el = document.getElementById(IDS.messages);
        if (!el) {
            return {};
        }
        try {
            return JSON.parse(el.textContent) || {};
        } catch (e) {
            return {};
        }
    }

    function rowOf(input) {
        if (!input) {
            return null;
        }
        return input.closest('.form-group, .row.mb-3, .row, .mb-3') || input.parentElement;
    }

    function setRowVisible(input, visible) {
        var row = rowOf(input);
        if (row) {
            row.classList.toggle('d-none', !visible);
        }
    }

    function toWallTime(date) {
        var parts = {};
        formDateTimeFormatter.formatToParts(date).forEach(function (part) {
            parts[part.type] = part.value;
        });
        var wallTime = new Date(0);
        wallTime.setUTCFullYear(parts.year, parts.month - 1, parts.day);
        wallTime.setUTCHours(parts.hour, parts.minute, parts.second, date.getUTCMilliseconds());
        return wallTime;
    }

    function timeZoneOffset(timestamp) {
        return toWallTime(new Date(timestamp)).getTime() - timestamp;
    }

    function matchingLocalDates(wallTime) {
        if (isNaN(wallTime)) {
            return [];
        }
        var nearbyOffsets = new Set([
            timeZoneOffset(wallTime - 24 * HOUR_MS),
            timeZoneOffset(wallTime + 24 * HOUR_MS),
        ]);
        var matchingDates = [];
        nearbyOffsets.forEach(function (offset) {
            var date = new Date(wallTime - offset);
            if (toWallTime(date).getTime() === wallTime) {
                matchingDates.push(date);
            }
        });
        return matchingDates;
    }

    function parseDateTimeLocal(value) {
        var dates = matchingLocalDates(Date.parse(value + 'Z'));
        // Django rejects both nonexistent and ambiguous datetime-local values.
        return dates.length === 1 ? dates[0] : null;
    }

    function parseFloatOrNull(value) {
        var num = parseFloat(value);
        return isNaN(num) ? null : num;
    }

    function formatNumber(num, maxDecimals) {
        if (!isFinite(num)) {
            return String(num);
        }
        var factor = Math.pow(10, maxDecimals === undefined ? 2 : maxDecimals);
        return String(Math.round(num * factor) / factor);
    }

    // Format dates using the site language (the <html lang> attribute set
    // by Django) rather than the browser locale, e.g. "Ke 4.11. 16:13" in
    // Finnish and "Wed, 4 Nov, 16:13" in English.
    function siteLocale() {
        return document.documentElement.lang || undefined;
    }

    // withYear: include the year in the date part (used for timelines
    // longer than a year).
    function formatDateTime(date, withYear) {
        var wallTime = toWallTime(date);
        try {
            var locale = siteLocale() || 'en';
            var weekday = wallTime.toLocaleDateString(locale, { weekday: 'short', timeZone: 'UTC' });
            weekday = weekday.charAt(0).toUpperCase() + weekday.slice(1);
            var day = wallTime.getUTCDate();
            var dayMonth;
            if (/^fi/i.test(locale)) {
                // Finnish style: "4.11." or "4.11.2026"
                dayMonth = day + '.' + (wallTime.getUTCMonth() + 1) + '.';
                if (withYear) {
                    dayMonth += wallTime.getUTCFullYear();
                }
            } else {
                // English style: "4 Nov" or "4 Nov 2026"
                var month = wallTime.toLocaleDateString(locale, { month: 'short', timeZone: 'UTC' });
                dayMonth = day + ' ' + month;
                if (withYear) {
                    dayMonth += ' ' + wallTime.getUTCFullYear();
                }
            }
            var time = wallTime.toISOString().slice(11, 16);
            var sep = /^fi/i.test(locale) ? ' ' : ', ';
            return weekday + sep + dayMonth + sep + time;
        } catch (e) {
            return wallTime.toISOString().slice(0, 16).replace('T', ' ');
        }
    }

    function toDateTimeLocal(date) {
        return toWallTime(date).toISOString().slice(0, 19);
    }

    function normalizeDateTimeLocal(value) {
        var wallTime = Date.parse(value + 'Z');
        if (isNaN(wallTime) || matchingLocalDates(wallTime).length) {
            return value;
        }
        // Landed in a spring-forward DST gap; step past it using the
        // pre-transition offset.
        var preOffset = timeZoneOffset(wallTime - 24 * HOUR_MS);
        return toDateTimeLocal(new Date(wallTime - preOffset));
    }

    function clear(node) {
        while (node.firstChild) {
            node.removeChild(node.firstChild);
        }
    }

    function showMessage(container, text, danger) {
        clear(container);
        var p = document.createElement('p');
        p.className = 'small mb-0 ' + (danger ? 'text-danger' : 'text-body-secondary');
        p.textContent = text;
        container.appendChild(p);
    }

    // ------------------------------------------------------------------
    // Field state
    // ------------------------------------------------------------------

    function readState() {
        var enabledInput = document.getElementById(IDS.enabled);
        var lateAllowedInput = document.getElementById(IDS.lateAllowed);
        var readingEnabledInput = document.getElementById(IDS.readingEnabled);
        var decaySteps = parseFloatOrNull(
            (document.getElementById(IDS.decaySteps) || {}).value);
        return {
            enabled: Boolean(enabledInput && enabledInput.checked),
            lateAllowed: Boolean(lateAllowedInput && lateAllowedInput.checked),
            readingEnabled: Boolean(readingEnabledInput && readingEnabledInput.checked),
            reading: parseDateTimeLocal(
                (document.getElementById(IDS.readingOpening) || {}).value),
            opening: parseDateTimeLocal(
                (document.getElementById(IDS.opening) || {}).value),
            early: parseDateTimeLocal(
                (document.getElementById(IDS.earlyDeadline) || {}).value),
            closing: parseDateTimeLocal(
                (document.getElementById(IDS.closing) || {}).value),
            late: parseDateTimeLocal(
                (document.getElementById(IDS.lateDeadline) || {}).value),
            bonus: parseFloatOrNull((document.getElementById(IDS.bonus) || {}).value),
            decaySteps: decaySteps === null ? defaultDecaySteps : decaySteps,
            latePenalty: parseFloatOrNull(
                (document.getElementById(IDS.latePenalty) || {}).value),
        };
    }

    function earlyBonusActive(state) {
        return state.enabled && state.bonus > 0 && state.bonus <= 1
            && Number.isInteger(state.decaySteps) && state.decaySteps >= 0
            && state.opening && state.early && state.closing
            && state.early > state.opening && state.early < state.closing;
    }

    // ------------------------------------------------------------------
    // Shared x scale: both charts use the same domain and pixel range so
    // their timelines line up with each other. Dates that would stretch
    // the axis far beyond the important core dates (a late submission
    // deadline months away, reading material opening long before) are
    // clipped: they are marked at the chart edges instead of squishing
    // the rest of the schedule.
    // ------------------------------------------------------------------

    // Clip an outlier date when it extends more than twice the core span
    // (at least 4 hours) beyond the core dates.
    function clipThreshold(coreSpanMs) {
        return 2 * Math.max(coreSpanMs, 4 * HOUR_MS);
    }

    function computeXDomain(state) {
        var core = [];
        [state.opening, state.enabled ? state.early : null, state.closing]
            .forEach(function (date) {
                if (date) {
                    core.push(date.getTime());
                }
            });
        if (!core.length) {
            return null;
        }
        var coreMin = Math.min.apply(null, core);
        var coreMax = Math.max.apply(null, core);
        var threshold = clipThreshold(coreMax - coreMin);

        var readingClipped = Boolean(state.readingEnabled && state.reading
            && state.reading.getTime() < coreMin - threshold);
        var lateClipped = Boolean(state.lateAllowed && state.late
            && state.late.getTime() > coreMax + threshold);

        var times = core.slice();
        if (state.readingEnabled && state.reading && !readingClipped) {
            times.push(state.reading.getTime());
        }
        if (state.lateAllowed && state.late && !lateClipped) {
            times.push(state.late.getTime());
        }
        var now = Date.now();
        if (now >= coreMin - threshold && now <= coreMax + threshold) {
            times.push(now);
        }
        var minT = Math.min.apply(null, times);
        var maxT = Math.max.apply(null, times);
        var span = Math.max(maxT - minT, 60 * 1000);
        minT -= span * 0.04;
        maxT += span * 0.04;
        return {
            domain: [new Date(minT), new Date(maxT)],
            readingClipped: readingClipped,
            lateClipped: lateClipped,
        };
    }

    // ------------------------------------------------------------------
    // Chart 1: general timeline of the main dates
    // ------------------------------------------------------------------

    function renderTimelineChart(state, x, clipped, withYear) {
        var container = document.getElementById(IDS.timeline);
        if (!container) {
            return;
        }
        clear(container);

        var events = [];
        if (state.readingEnabled && state.reading) {
            events.push({ date: state.reading, label: messages.readingLabel,
                field: IDS.readingOpening, clipped: clipped.readingClipped });
        }
        if (state.opening) {
            events.push({ date: state.opening, label: messages.openingLabel,
                field: IDS.opening });
        }
        if (state.enabled && state.early) {
            events.push({ date: state.early, label: messages.earlyLabel,
                field: IDS.earlyDeadline });
        }
        if (state.closing) {
            events.push({ date: state.closing, label: messages.closingLabel,
                field: IDS.closing });
        }
        if (state.lateAllowed && state.late) {
            events.push({ date: state.late, label: messages.lateLabel,
                field: IDS.lateDeadline, clipped: clipped.lateClipped });
        }
        if (!events.length) {
            showMessage(container, messages.invalid);
            return;
        }

        var width = Math.max(container.clientWidth || 0, 320);
        var height = 92;
        var now = new Date();

        // Event markers. Labels alternate above and below the axis, and
        // within each row labels that would overlap are staggered onto
        // further rows. The level search is capped so that pathological
        // inputs (e.g. many labels clamped to the same position) cannot
        // loop forever.
        var MAX_LABEL_ROWS = 4;
        var rows = { above: [], below: [] };
        events.forEach(function (event, idx) {
            var above = idx % 2 === 0;
            var halfWidth = Math.max(event.label.length, 16) * 5.5 / 2 + 4;
            var lx = Math.min(Math.max(x(event.date), PLOT_LEFT + halfWidth),
                width - PLOT_RIGHT - halfWidth);
            var row = rows[above ? 'above' : 'below'];
            var level = 0;
            while (level < MAX_LABEL_ROWS && row.some(function (placed) {
                return placed.level === level && Math.abs(placed.lx - lx) < placed.halfWidth + halfWidth;
            })) {
                level++;
            }
            row.push({ lx: lx, halfWidth: halfWidth, level: level });
            event._lx = lx;
            event._halfWidth = halfWidth;
            event._above = above;
            event._level = level;
        });
        // Grow the SVG so that staggered label rows fit.
        var maxAbove = 0;
        var maxBelow = 0;
        events.forEach(function (event) {
            if (event._above) {
                maxAbove = Math.max(maxAbove, event._level);
            } else {
                maxBelow = Math.max(maxBelow, event._level);
            }
        });
        var axisY = Math.max(height / 2, 34 + maxAbove * 24 + 12);
        height = axisY + 26 + (maxBelow + 1) * 24 + 4;

        var svg = d3.select(container).append('svg')
            .attr('width', width)
            .attr('height', height)
            .attr('role', 'img')
            .attr('aria-label', messages.timelineTitle);

        // Axis line.
        svg.append('line')
            .attr('x1', PLOT_LEFT).attr('x2', width - PLOT_RIGHT)
            .attr('y1', axisY).attr('y2', axisY)
            .attr('stroke', 'var(--bs-border-color)')
            .attr('stroke-width', 2);

        // "Now" marker starts below its label when within the visible plot range.
        var nowX = x(now);
        var nowMask = null;
        if (nowX >= PLOT_LEFT && nowX <= width - PLOT_RIGHT) {
            var nowLabelY = 10;
            var nowMaskId = 'module-schedule-now-mask';
            nowMask = svg.append('defs').append('mask')
                .attr('id', nowMaskId)
                .attr('maskUnits', 'userSpaceOnUse')
                .attr('x', 0).attr('y', 0)
                .attr('width', width).attr('height', height);
            nowMask.append('rect')
                .attr('width', width).attr('height', height)
                .attr('fill', 'white');
            svg.append('line')
                .attr('x1', nowX).attr('x2', nowX)
                .attr('y1', nowLabelY + 4).attr('y2', height)
                .attr('stroke', 'var(--bs-danger)')
                .attr('stroke-dasharray', '4,3')
                .attr('stroke-width', 1.5)
                .attr('mask', 'url(#' + nowMaskId + ')');
            svg.append('text')
                .attr('x', nowX).attr('y', nowLabelY)
                .attr('text-anchor', 'middle')
                .attr('font-size', 10)
                .attr('fill', 'var(--bs-danger)')
                .text(messages.now);
        }

        function maskLabel(label) {
            if (!nowMask) {
                return function () {};
            }
            var gap = nowMask.append('rect').attr('fill', 'black');
            function updateGap() {
                var bounds = label.node().getBBox();
                gap.attr('x', bounds.x - 2).attr('y', bounds.y - 2)
                    .attr('width', bounds.width + 4).attr('height', bounds.height + 4);
            }
            updateGap();
            return updateGap;
        }

        events.forEach(function (event) {
            var ex = x(event.date);
            var above = event._above;
            var level = event._level;
            var labelY = above
                ? axisY - 22 - level * 24
                : axisY + 26 + level * 24;
            if (event.clipped) {
                // The date is far outside the visible range: draw a
                // continuation marker at the chart edge instead of the
                // actual position.
                var atStart = event.date.getTime() < x.domain()[0].getTime();
                ex = atStart ? PLOT_LEFT : width - PLOT_RIGHT;
                svg.append('text')
                    .attr('x', ex + (atStart ? 4 : -4))
                    .attr('y', axisY + (above ? -6 : 14))
                    .attr('text-anchor', atStart ? 'start' : 'end')
                    .attr('font-size', 12)
                    .attr('fill', 'var(--bs-link-hover-color)')
                    .text(atStart ? '\u00AB' : '\u00BB');
                var clippedText = svg.append('text')
                    .attr('x', ex + (atStart ? 4 : -4))
                    .attr('y', axisY + (above ? -6 : 14))
                    .attr('text-anchor', atStart ? 'start' : 'end')
                    .attr('font-size', 10)
                    .attr('fill', 'var(--bs-body-color)');
                clippedText.append('tspan')
                    .attr('x', ex + (atStart ? 4 : -4))
                    .attr('dy', above ? -14 : 26)
                    .text(event.label + ' \u00AB' + formatDateTime(event.date, withYear) + '\u00BB');
                maskLabel(clippedText);
                return;
            }
            svg.append('line')
                .attr('x1', ex).attr('x2', ex)
                .attr('y1', above ? axisY - 8 : axisY + 4)
                .attr('y2', above ? axisY - 4 : axisY + 8)
                .attr('stroke', 'var(--bs-link-hover-color)');
            var tick = svg.select('line:last-of-type');
            var marker = svg.append('circle')
                .attr('cx', ex).attr('cy', axisY)
                .attr('r', 5)
                .attr('fill', 'var(--bs-link-hover-color)');
            var text = svg.append('text')
                .attr('x', event._lx)
                .attr('y', labelY)
                .attr('text-anchor', 'middle')
                .attr('font-size', 10)
                .attr('fill', 'var(--bs-body-color)');
            text.append('tspan')
                .attr('x', event._lx)
                .attr('dy', 0)
                .text(event.label);
            text.append('tspan')
                .attr('x', event._lx)
                .attr('dy', 11)
                .attr('fill', 'var(--bs-secondary-color)')
                .text(formatDateTime(event.date, withYear));
            var updateLabelGap = maskLabel(text);

            if (!event.field) {
                return;
            }
            // Draggable marker: dragging snaps to full hours and updates the
            // corresponding datetime input (horizontal only). While dragging,
            // only the marker and its timestamp label move; the charts are
            // re-rendered on drag end (re-rendering during the drag would
            // destroy the node being dragged).
            var input = document.getElementById(event.field);
            if (!input || input.disabled || input.readOnly) {
                return;
            }
            marker.attr('cursor', 'ew-resize');
            var timeLabel = text.select('tspan:last-of-type');
            var drag = d3.drag()
                .on('start', function () {
                    marker.raise().attr('r', 7);
                })
                .on('drag', function () {
                    // d3 v4: the current pointer position is in d3.event.
                    var value = toDateTimeLocal(x.invert(d3.event.x)).slice(0, 13) + ':00';
                    var t = parseDateTimeLocal(value);
                    if (!t) {
                        return;
                    }
                    input.value = value;
                    timeLabel.text(formatDateTime(t, withYear));
                    updateLabelGap();
                    marker.attr('cx', x(t));
                    tick.attr('x1', x(t)).attr('x2', x(t));
                })
                .on('end', function () {
                    marker.attr('r', 5);
                    input.dispatchEvent(new Event('input', { bubbles: true }));
                    input.dispatchEvent(new Event('change', { bubbles: true }));
                });
            marker.call(drag);
        });
    }

    // ------------------------------------------------------------------
    // Chart 2: points over time
    // ------------------------------------------------------------------

    // Mirrors CourseModule.get_early_submission_bonus_tier/taper_steps.
    // Returns a step-function: each point is the level held from its time
    // until the next point's time.
    function buildBonusPoints(state, bonusPct) {
        var points = [];
        var early = state.early;
        var closing = state.closing;

        var windowMs = closing.getTime() - early.getTime();
        var fullSteps = Math.floor(state.decaySteps);
        if (fullSteps <= 0) {
            // Linear decay from the full bonus at the early deadline to no
            // bonus at the module deadline.
            points.push({ t: early.getTime(), v: 100 + bonusPct });
            points.push({ t: closing.getTime(), v: 100 });
            return points;
        }

        if (fullSteps > MAX_GRAPH_STEPS) {
            // Too many steps to draw individually: sample the ramp.
            var samples = MAX_GRAPH_STEPS;
            for (var i = 0; i <= samples; i++) {
                var frac = i / samples;
                points.push({
                    t: early.getTime() + frac * windowMs,
                    v: 100 + bonusPct * (1 - frac),
                });
            }
            return points;
        }

        // Staircase: the full bonus holds from the opening time until the
        // early deadline; the bonus then drops in equal steps so that it
        // reaches zero exactly at the module deadline.
        points.push({ t: early.getTime(), v: 100 + bonusPct });
        var prevT = early.getTime();
        var stepMs = windowMs / fullSteps;
        for (var step = 0; step < fullSteps; step++) {
            var fraction = (fullSteps - step - 1) / fullSteps;
            var stepEnd = early.getTime() + (step + 1) * stepMs;
            points.push({ t: prevT, v: 100 + bonusPct * fraction });
            points.push({ t: stepEnd, v: 100 + bonusPct * fraction });
            prevT = stepEnd;
        }
        return points;
    }

    // ------------------------------------------------------------------
    // Validation: mirrors CourseModule.clean() so the teacher sees the
    // same errors client-side that the server would raise on submit.
    // Returns a list of { field, message } for the invalid fields.
    // ------------------------------------------------------------------

    function validateSchedule(state) {
        var errors = [];
        [
            [IDS.opening, state.opening, true],
            [IDS.closing, state.closing, true],
            [IDS.readingOpening, state.reading, state.readingEnabled],
            [IDS.earlyDeadline, state.early, state.enabled],
            [IDS.lateDeadline, state.late, state.lateAllowed],
        ].forEach(function ([id, date, enabled]) {
            var input = document.getElementById(id);
            if (enabled && !date && input && input.value) {
                errors.push({ field: id, message: messages.errors.local_time, invalidLocalTime: true });
            }
        });
        if (!state.opening || !state.closing) {
            return errors;
        }
        if (state.opening.getTime() > state.closing.getTime()) {
            errors.push({ field: IDS.opening, message: messages.errors.opening_time });
        }
        if (state.enabled && state.early) {
            if (state.early.getTime() <= state.opening.getTime()) {
                errors.push({
                    field: IDS.earlyDeadline,
                    message: messages.errors.early_submission_deadline[0],
                });
            } else if (state.early.getTime() >= state.closing.getTime()) {
                errors.push({
                    field: IDS.earlyDeadline,
                    message: messages.errors.early_submission_deadline[1],
                });
            }
        }
        if (state.lateAllowed && state.late
                && state.late.getTime() <= state.closing.getTime()) {
            errors.push({
                field: IDS.lateDeadline,
                message: messages.errors.late_submission_deadline,
            });
        }
        if (state.readingEnabled && state.reading
                && state.reading.getTime() > state.opening.getTime()) {
            errors.push({
                field: IDS.readingOpening,
                message: messages.errors.reading_opening_time,
            });
        }
        return errors;
    }

    function dateFieldsSnapshot() {
        return [
            IDS.readingOpening, IDS.opening, IDS.earlyDeadline,
            IDS.closing, IDS.lateDeadline,
        ].map(function (id) {
            var input = document.getElementById(id);
            return input ? input.value : '';
        }).join('|');
    }

    function orderErrorMessages() {
        var errs = messages.errors || {};
        var list = [
            errs.opening_time,
            errs.late_submission_deadline,
            errs.reading_opening_time,
        ];
        if (Array.isArray(errs.early_submission_deadline)) {
            list = list.concat(errs.early_submission_deadline);
        }
        return list.filter(Boolean);
    }

    function clearServerErrorsFor(input, row) {
        var errorWrapper = document.getElementById(input.id + '_error');
        if (errorWrapper && row && row.contains(errorWrapper)) {
            errorWrapper.remove();
        }
        if (row) {
            row.querySelectorAll('.invalid-feedback:not(.module-schedule-error)').forEach(function (el) {
                el.remove();
            });
        }
        delete serverErrorInitialValues[input.id];
    }

    // Mark the invalid inputs with the Bootstrap "is-invalid" class and
    // show the error message under each field.
    function applyValidationErrors(errors) {
        var fields = [
            IDS.readingOpening, IDS.opening, IDS.earlyDeadline,
            IDS.closing, IDS.lateDeadline,
        ];
        var datesChanged = dateFieldsSnapshot() !== initialDateSnapshot;
        var orderMsgs = orderErrorMessages();
        fields.forEach(function (id) {
            var input = document.getElementById(id);
            if (!input) {
                return;
            }
            var row = rowOf(input);
            var serverFeedbacks = row
                ? Array.prototype.slice.call(row.querySelectorAll('.invalid-feedback:not(.module-schedule-error)'))
                : [];
            if (Object.prototype.hasOwnProperty.call(serverErrorInitialValues, id)) {
                var valueChanged = input.value !== serverErrorInitialValues[id];
                var onlyOrderErrors = serverFeedbacks.length > 0 && serverFeedbacks.every(function (el) {
                    return orderMsgs.indexOf(el.textContent.trim()) !== -1;
                });
                if (valueChanged || (datesChanged && onlyOrderErrors)) {
                    clearServerErrorsFor(input, row);
                    serverFeedbacks = [];
                }
            }
            var error = errors.find(function (e) { return e.field === id; });
            var hasServerError = serverFeedbacks.length > 0;
            input.setCustomValidity(error && error.invalidLocalTime ? error.message : '');
            input.classList.toggle('is-invalid', Boolean(error) || hasServerError);
            var feedbackId = id + '_schedule_error';
            var old = document.getElementById(feedbackId);
            if (old) {
                old.remove();
            }
            if (error && row && !serverFeedbacks.some(function (el) {
                return el.textContent.trim() === error.message;
            })) {
                var feedback = document.createElement('div');
                feedback.id = feedbackId;
                feedback.className = 'module-schedule-error invalid-feedback d-block';
                feedback.textContent = error.message;
                row.appendChild(feedback);
            }
        });
        [IDS.bonus, IDS.decaySteps, IDS.latePenalty].forEach(function (id) {
            if (!Object.prototype.hasOwnProperty.call(serverErrorInitialValues, id)) {
                return;
            }
            var input = document.getElementById(id);
            if (!input || input.value === serverErrorInitialValues[id]) {
                return;
            }
            clearServerErrorsFor(input, rowOf(input));
            input.classList.remove('is-invalid');
        });
    }

    function renderPointsChart(state, x, clipped, withYear, warnings) {
        var container = document.getElementById(IDS.points);
        if (!container) {
            return;
        }
        clear(container);

        if (!state.opening || !state.closing
                || state.closing.getTime() <= state.opening.getTime()) {
            showMessage(container, messages.invalid);
            return;
        }

        var bonusActive = earlyBonusActive(state);
        var bonusPct = bonusActive ? state.bonus * 100 : 0;

        var lateActive = state.lateAllowed && state.late
            && state.late.getTime() > state.closing.getTime()
            && state.latePenalty !== null && state.latePenalty >= 0 && state.latePenalty <= 1;
        var lateLevel = lateActive ? Math.max(0, 100 * (1 - state.latePenalty)) : 0;

        var xStart = state.opening.getTime();
        var xEnd = lateActive ? state.late.getTime() : state.closing.getTime();
        // When the late deadline is clipped, the plateau is truncated at the
        // chart edge and marked as continuing beyond it.
        var lateClipped = clipped.lateClipped;
        if (lateClipped) {
            xEnd = x.domain()[1].getTime();
        }

        var series = [];
        var peak = 100;
        if (bonusActive) {
            series.push({ t: xStart, v: 100 + bonusPct });
            series = series.concat(buildBonusPoints(state, bonusPct));
            peak = 100 + bonusPct;
        } else {
            series.push({ t: xStart, v: 100 });
            series.push({ t: state.closing.getTime(), v: 100 });
        }
        if (lateActive) {
            series.push({ t: state.closing.getTime(), v: 100 });
            if (lateLevel < 100) {
                // The penalty reduces the points during the late period.
                series.push({ t: state.closing.getTime(), v: lateLevel });
                series.push({ t: xEnd, v: lateLevel });
                if (!lateClipped) {
                    // No points are awarded after the late submission deadline.
                    series.push({ t: xEnd, v: 0 });
                }
            } else {
                // Zero penalty: full points until the late deadline.
                series.push({ t: xEnd, v: 100 });
                if (!lateClipped) {
                    series.push({ t: xEnd, v: 0 });
                }
            }
        }

        var width = Math.max(container.clientWidth || 0, 320);
        var height = 172;
        var margin = { top: 14, right: PLOT_RIGHT, bottom: 26, left: PLOT_LEFT };

        var yMax = Math.max(100, Math.ceil(peak / 25) * 25);
        var y = d3.scaleLinear()
            .domain([0, yMax])
            .range([height - margin.bottom, margin.top]);

        var svg = d3.select(container).append('svg')
            .attr('width', width)
            .attr('height', height)
            .attr('role', 'img')
            .attr('aria-label', messages.pointsTitle);

        // Horizontal gridlines and the 100% reference line.
        var gridValues = [];
        for (var gv = 0; gv <= yMax; gv += 25) {
            gridValues.push(gv);
        }
        svg.selectAll('line.grid').data(gridValues).enter().append('line')
            .attr('class', 'grid')
            .attr('x1', margin.left).attr('x2', width - margin.right)
            .attr('y1', function (d) { return y(d); })
            .attr('y2', function (d) { return y(d); })
            .attr('stroke', function (d) {
                return d === 100 ? 'var(--bs-body-color)' : 'var(--bs-border-color)';
            })
            .attr('stroke-dasharray', function (d) { return d === 100 ? 'none' : '3,3'; })
            .attr('stroke-width', function (d) { return d === 100 ? 1 : 0.75; })
            .attr('opacity', function (d) { return d === 100 ? 0.5 : 1; });

        // Area under the curve and the curve itself.
        var area = d3.area()
            .x(function (d) { return x(d.t); })
            .y0(y(0))
            .y1(function (d) { return y(d.v); });
        var line = d3.line()
            .x(function (d) { return x(d.t); })
            .y(function (d) { return y(d.v); });

        svg.append('path')
            .datum(series)
            .attr('d', area)
            .attr('fill', 'var(--bs-link-hover-color)')
            .attr('opacity', 0.15);
        svg.append('path')
            .datum(series)
            .attr('d', line)
            .attr('fill', 'none')
            .attr('stroke', 'var(--bs-link-hover-color)')
            .attr('stroke-width', 2);

        // Annotations: bonus peak and late plateau level.
        if (bonusActive) {
            svg.append('text')
                .attr('x', Math.min(x(state.early.getTime()) + 5,
                    width - margin.right - 40))
                .attr('y', y(100 + bonusPct) - 5)
                .attr('font-size', 10)
                .attr('fill', 'var(--bs-link-hover-color)')
                .text('+' + formatNumber(bonusPct, 1) + '%');
        }
        if (lateActive) {
            svg.append('text')
                .attr('x', width - margin.right - 4)
                .attr('y', y(lateLevel) - 5)
                .attr('text-anchor', 'end')
                .attr('font-size', 10)
                .attr('fill', 'var(--bs-secondary-color)')
                .text(formatNumber(lateLevel, 1) + '%');
            if (lateClipped) {
                // The plateau continues beyond the visible range.
                svg.append('text')
                    .attr('x', width - margin.right - 4)
                    .attr('y', y(lateLevel) + 14)
                    .attr('text-anchor', 'end')
                    .attr('font-size', 12)
                    .attr('fill', 'var(--bs-link-hover-color)')
                    .text('\u00BB');
            }
        }

        // Axes. d3's default axis styling uses near-black fills; override
        // with theme variables so the axes stay visible in dark mode.
        var axisColor = 'var(--bs-secondary-color)';
        var axisLine = 'var(--bs-border-color)';
        svg.append('g')
            .attr('transform', 'translate(0,' + (height - margin.bottom) + ')')
            .call(d3.axisBottom(x).ticks(6).tickFormat(function (d) {
                return formatDateTime(d, withYear);
            }))
            .call(function (g) {
                g.selectAll('text').attr('font-size', 10).attr('fill', axisColor);
                g.selectAll('line, path').attr('stroke', axisLine);
            });
        svg.append('g')
            .attr('transform', 'translate(' + margin.left + ',0)')
            .call(d3.axisLeft(y).tickValues(gridValues).tickFormat(function (d) {
                return d + '%';
            }))
            .call(function (g) {
                g.selectAll('text').attr('font-size', 10).attr('fill', axisColor);
                g.selectAll('line, path').attr('stroke', axisLine);
            });

        if (warnings.length) {
            var p = document.createElement('p');
            p.className = 'small text-danger mb-0 mt-1';
            p.textContent = warnings.map(function (e) { return e.message; }).join(' ');
            container.appendChild(p);
        }
    }

    // ------------------------------------------------------------------
    // Decay steps input: rebuilt as an inline sentence
    // "After the early deadline, bonus drops to zero in [N] steps."
    // using translated fragments around the input.
    // ------------------------------------------------------------------

    function installDecayStepsSentence() {
        var input = document.getElementById(IDS.decaySteps);
        if (!input) {
            return;
        }
        var row = rowOf(input);
        if (!row) {
            return;
        }
        // Remove the field's own label and help text; the custom structure
        // below replaces them. Preserve any server-rendered validation errors
        // and the aria-describedby wrapper created by django-bootstrap5.
        var errorWrapper = document.getElementById(input.id + '_error');
        var hasErrorWrapper = Boolean(errorWrapper && row.contains(errorWrapper));
        var feedbacks = hasErrorWrapper
            ? []
            : Array.prototype.slice.call(row.querySelectorAll('.invalid-feedback'));
        var label = row.querySelector('label');
        if (label) {
            label.remove();
        }
        var help = row.querySelector('.form-text');
        if (help) {
            help.remove();
        }
        input.classList.add('form-control');
        input.style.minWidth = '4.5rem';

        // Label above the input group.
        var labelEl = document.createElement('label');
        labelEl.className = 'form-label';
        labelEl.setAttribute('for', input.id);
        labelEl.textContent = messages.decayLabel || '';

        // Input group: prefix text, input, suffix text, and any unwrapped feedback.
        var group = document.createElement('div');
        group.className = 'input-group input-group-sm has-validation';
        var prefix = document.createElement('span');
        prefix.className = 'input-group-text';
        prefix.textContent = messages.decayPrefix || '';
        var suffix = document.createElement('span');
        suffix.className = 'input-group-text';
        suffix.textContent = messages.decaySuffix || '';
        group.appendChild(prefix);
        group.appendChild(input);
        group.appendChild(suffix);
        feedbacks.forEach(function (feedback) {
            group.appendChild(feedback);
        });

        row.appendChild(labelEl);
        row.appendChild(group);
        if (hasErrorWrapper) {
            errorWrapper.querySelectorAll('.invalid-feedback').forEach(function (el) {
                el.classList.add('d-block');
            });
            row.appendChild(errorWrapper);
        }
        if (typeof bootstrap !== 'undefined') {
            decayTooltip = new bootstrap.Tooltip(input, {
                title: function () { return decayTooltipText; },
            });
            input.addEventListener('inserted.bs.tooltip', function () {
                var inner = decayTooltip.tip && decayTooltip.tip.querySelector('.tooltip-inner');
                if (inner) {
                    inner.style.whiteSpace = 'pre-line';
                }
            });
        }
    }

    function getDecayTooltipText(state, steps) {
        if (!earlyBonusActive(state) || !Number.isInteger(steps) || steps < 0) {
            return messages.decayHelp;
        }

        var language = document.documentElement.lang || undefined;
        var formatPercent = new Intl.NumberFormat(language, {
            style: 'percent', maximumSignificantDigits: 6,
        }).format;
        var bonus = formatPercent(state.bonus);
        if (steps === 0) {
            return messages.decayLinear.replace('{bonus}', bonus);
        }
        if (steps === 1) {
            return messages.decayImmediate.replace('{bonus}', bonus);
        }
        if (steps > 5) {
            return messages.decayTaper.replace('{bonus}', bonus)
                .replace('{steps}', new Intl.NumberFormat(language).format(steps));
        }

        var tiers = [];
        for (var step = 0; step < steps; step++) {
            tiers.push(formatPercent(state.bonus * ((steps - step - 1) / steps)));
        }
        var remaining = new Intl.ListFormat(language).format(tiers.slice(1));
        return messages.decayTiers.replace('{bonus}', bonus)
            .replace('{first}', tiers[0]).replace('{remaining}', remaining);
    }

    function updateDecayTooltip(state) {
        if (!decayTooltip) {
            return;
        }
        if (!state.enabled) {
            decayTooltip.hide();
            return;
        }
        var steps = document.getElementById(IDS.decaySteps).valueAsNumber;
        var text = getDecayTooltipText(state, steps);
        if (text !== decayTooltipText) {
            decayTooltipText = text;
            decayTooltip.setContent({ '.tooltip-inner': text });
        }
    }

    // ------------------------------------------------------------------
    // Copy schedule from another module: fills the schedule fields from
    // the selected module's serialized schedule.
    // ------------------------------------------------------------------

    function installCopyControl() {
        var dataEl = document.getElementById('module-schedule-copy-data');
        var select = document.getElementById('module-copy-source');
        var row = document.getElementById('module-schedule-copy');
        var apply = document.getElementById('module-copy-apply');
        if (!dataEl || !select || !row || !apply) {
            return;
        }
        var schedules;
        try {
            schedules = JSON.parse(dataEl.textContent) || [];
        } catch (e) {
            schedules = [];
        }
        if (!schedules.length) {
            return;
        }
        schedules.forEach(function (schedule) {
            var option = document.createElement('option');
            option.value = String(schedule.id);
            option.textContent = schedule.name;
            select.appendChild(option);
        });
        row.hidden = false;
        apply.addEventListener('click', function () {
            var schedule = schedules.find(
                function (s) { return String(s.id) === select.value; });
            if (!schedule) {
                return;
            }
            var fields = {
                readingOpening: schedule.reading_opening_time,
                opening: schedule.opening_time,
                closing: schedule.closing_time,
            };
            // Inactive inputs aren't submitted. Keep the destination's saved
            // settings rather than showing copied values that wouldn't be saved.
            if (schedule.early_submission_bonus_in_use) {
                fields.earlyDeadline = schedule.early_submission_deadline;
            }
            if (schedule.late_submissions_allowed) {
                fields.lateDeadline = schedule.late_submission_deadline;
            }
            Object.keys(fields).forEach(function (key) {
                var input = document.getElementById(IDS[key]);
                if (!input) {
                    return;
                }
                var value = fields[key];
                input.value = value ? value.slice(0, 19) : '';
            });
            var bonusEnabled = document.getElementById(IDS.enabled);
            var lateAllowed = document.getElementById(IDS.lateAllowed);
            var readingEnabled = document.getElementById(IDS.readingEnabled);
            if (bonusEnabled) {
                bonusEnabled.checked = Boolean(schedule.early_submission_bonus_in_use);
            }
            if (lateAllowed) {
                lateAllowed.checked = Boolean(schedule.late_submissions_allowed);
            }
            if (readingEnabled) {
                readingEnabled.checked = Boolean(schedule.reading_opening_time);
            }
            var bonus = document.getElementById(IDS.bonus);
            if (bonus && schedule.early_submission_bonus_in_use) {
                bonus.value = String(schedule.early_submission_bonus);
            }
            var steps = document.getElementById(IDS.decaySteps);
            if (steps && schedule.early_submission_bonus_in_use) {
                steps.value = String(schedule.early_bonus_decay_steps);
            }
            var penalty = document.getElementById(IDS.latePenalty);
            if (penalty && schedule.late_submissions_allowed) {
                penalty.value = String(schedule.late_submission_penalty);
            }
            renderAll();
        });
    }

    // ------------------------------------------------------------------
    // Orchestration
    // ------------------------------------------------------------------

    // Find the common row that contains both the given input and the
    // given checkbox, if any (fields sharing a row with their enabling
    // checkbox are hidden per column instead of per row).
    function rowSharing(input, checkbox) {
        var el = input.parentElement;
        while (el && el !== document.body) {
            if (el.contains(checkbox)) {
                return el;
            }
            el = el.parentElement;
        }
        return null;
    }

    function applyVisibility(state) {
        // Fields sharing a row with their enabling checkbox (the bonus and
        // late penalty groups) are hidden per column; standalone rows
        // (the reading opening time) are hidden as whole rows.
        document.querySelectorAll('[data-early-bonus-dependent]').forEach(function (input) {
            if (input.id === IDS.enabled) {
                return;
            }
            input.required = state.enabled;
            input.disabled = !state.enabled;
            var sharedRow = rowSharing(input, document.getElementById(IDS.enabled));
            if (sharedRow) {
                var col = input.closest('.col');
                if (col) {
                    col.classList.toggle('d-none', !state.enabled);
                }
            } else {
                setRowVisible(input, state.enabled);
            }
        });
        document.querySelectorAll('[data-late-penalty-dependent]').forEach(function (input) {
            input.required = state.lateAllowed;
            input.disabled = !state.lateAllowed;
            var sharedRow = rowSharing(input, document.getElementById(IDS.lateAllowed));
            if (sharedRow) {
                var col = input.closest('.col');
                if (col) {
                    col.classList.toggle('d-none', !state.lateAllowed);
                }
            } else {
                setRowVisible(input, state.lateAllowed);
            }
        });
        document.querySelectorAll('[data-reading-opening-dependent]').forEach(function (input) {
            input.disabled = !state.readingEnabled;
            setRowVisible(input, state.readingEnabled);
        });
        // The decay steps input lives inside its own label and is hidden
        // and disabled while the bonus is disabled.
        var stepsInput = document.getElementById(IDS.decaySteps);
        if (stepsInput) {
            stepsInput.disabled = !state.enabled;
            stepsInput.classList.toggle('d-none', !state.enabled);
        }
    }

    function renderAll() {
        var container = document.getElementById(IDS.container);
        if (!container) {
            return;
        }
        var state = readState();
        applyVisibility(state);
        updateDecayTooltip(state);
        var errors = validateSchedule(state);
        applyValidationErrors(errors);
        var anyDates = Boolean(state.opening || state.closing);
        var hasD3 = typeof d3 !== 'undefined';
        container.hidden = !anyDates || !hasD3;
        var shiftRow = document.getElementById('module-schedule-shift');
        if (shiftRow) {
            shiftRow.hidden = !anyDates || !hasD3;
        }
        if (!anyDates || !hasD3) {
            return;
        }
        var clipInfo = computeXDomain(state);
        if (!clipInfo) {
            return;
        }
        var width = Math.max(
            (document.getElementById(IDS.timeline) || {}).clientWidth || 0, 320);
        var x = d3.scaleUtc()
            .domain(clipInfo.domain)
            .range([PLOT_LEFT, width - PLOT_RIGHT]);
        // Show years in the dates only when the timeline spans more than
        // a year.
        var withYear = clipInfo.domain[1].getTime()
            - clipInfo.domain[0].getTime() > 365 * 24 * HOUR_MS;
        renderTimelineChart(state, x, clipInfo, withYear);
        renderPointsChart(state, x, clipInfo, withYear, errors);
    }

    // ------------------------------------------------------------------
    // Hour shifts use elapsed time; day and week shifts use calendar dates.
    // ------------------------------------------------------------------

    function shiftDates(delta, unit) {
        var fields = [
            IDS.readingOpening, IDS.opening, IDS.earlyDeadline,
            IDS.closing, IDS.lateDeadline,
        ];
        fields.forEach(function (id) {
            var input = document.getElementById(id);
            if (!input || input.disabled || !input.value) {
                return;
            }
            if (unit === 'days') {
                var wallTime = Date.parse(input.value + 'Z');
                if (isNaN(wallTime)) {
                    return;
                }
                var shiftedWall = wallTime + delta * 24 * HOUR_MS;
                input.value = normalizeDateTimeLocal(
                    new Date(shiftedWall).toISOString().slice(0, 19));
            } else {
                var date = parseDateTimeLocal(input.value);
                if (!date) {
                    return;
                }
                var prevValue = toDateTimeLocal(date);
                date.setTime(date.getTime() + delta * HOUR_MS);
                var shiftedValue = toDateTimeLocal(date);
                if (shiftedValue === prevValue) {
                    date.setTime(date.getTime() + delta * HOUR_MS);
                    shiftedValue = toDateTimeLocal(date);
                }
                input.value = shiftedValue;
            }
        });
    }

    function bindShiftButton(buttonId, delta, unit) {
        var button = document.getElementById(buttonId);
        if (!button) {
            return;
        }
        button.addEventListener('click', function () {
            shiftDates(delta, unit);
            renderAll();
        });
    }

    // Set the time part of all dates to the selected time, keeping each
    // field's date unchanged.
    function bindResetControl() {
        var apply = document.getElementById('module-reset-apply');
        var input = document.getElementById('module-reset-time');
        if (!apply || !input) {
            return;
        }
        apply.addEventListener('click', function () {
            var time = input.value;
            if (!/^\d{2}:\d{2}$/.test(time)) {
                return;
            }
            [IDS.readingOpening, IDS.opening, IDS.earlyDeadline,
                IDS.closing, IDS.lateDeadline].forEach(function (id) {
                var field = document.getElementById(id);
                if (!field || field.disabled || !field.value) {
                    return;
                }
                field.value = normalizeDateTimeLocal(field.value.split('T')[0] + 'T' + time);
            });
            renderAll();
        });
    }

    function init() {
        var decayStepsInput = document.getElementById(IDS.decaySteps);
        var container = document.getElementById(IDS.container);
        if (!decayStepsInput || !container) {
            return; // not the module edit form
        }
        var initialDecaySteps = parseFloatOrNull(decayStepsInput.defaultValue);
        defaultDecaySteps = (
            Number.isInteger(initialDecaySteps) && initialDecaySteps >= 0
                ? initialDecaySteps : 1
        );
        formDateTimeFormatter = new Intl.DateTimeFormat('en-GB', {
            timeZone: container.dataset.timeZone || undefined,
            year: 'numeric',
            month: '2-digit',
            day: '2-digit',
            hour: '2-digit',
            minute: '2-digit',
            second: '2-digit',
            hourCycle: 'h23',
        });
        messages = getMessages();
        installDecayStepsSentence();
        installCopyControl();

        initialDateSnapshot = dateFieldsSnapshot();
        [
            IDS.readingOpening, IDS.opening, IDS.earlyDeadline,
            IDS.closing, IDS.lateDeadline,
            IDS.bonus, IDS.decaySteps, IDS.latePenalty,
        ].forEach(function (id) {
            var input = document.getElementById(id);
            var row = rowOf(input);
            if (input && row && row.querySelector('.invalid-feedback:not(.module-schedule-error)')) {
                serverErrorInitialValues[id] = input.value;
            }
        });

        var watched = [
            IDS.enabled, IDS.lateAllowed, IDS.readingEnabled, IDS.earlyDeadline,
            IDS.bonus, IDS.decaySteps, IDS.opening, IDS.readingOpening, IDS.closing,
            IDS.lateDeadline, IDS.latePenalty,
        ];
        watched.forEach(function (id) {
            var input = document.getElementById(id);
            if (input) {
                input.addEventListener('change', renderAll);
                input.addEventListener('input', renderAll);
            }
        });

        var resizeTimer = null;
        window.addEventListener('resize', function () {
            if (resizeTimer) {
                clearTimeout(resizeTimer);
            }
            resizeTimer = setTimeout(renderAll, 150);
        });

        bindShiftButton('module-shift-hour-back', -1, 'hours');
        bindShiftButton('module-shift-hour-forward', 1, 'hours');
        bindShiftButton('module-shift-day-back', -1, 'days');
        bindShiftButton('module-shift-day-forward', 1, 'days');
        bindShiftButton('module-shift-week-back', -7, 'days');
        bindShiftButton('module-shift-week-forward', 7, 'days');
        bindResetControl();

        renderAll();
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();
