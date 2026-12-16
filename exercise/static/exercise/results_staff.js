(function($, document, window, undefined) {
    let currentScript = (document.currentScript ?
        $(document.currentScript) :
        $('script').last()); // Ugly solution for IE11

    /**
     * Simple hack to select DataTables language file depending on the HTML body class
     */
    var pageLanguageUrl = '';

    /**
     * URL to fetch exercise data from
     */
    const exercisesUrl = currentScript.data("exercisesUrl");

    /**
     * URL to fetch usertags from
     */
    const usertagsUrl = currentScript.data("usertagsUrl");

    /**
     * URL to fetch student data and submission results from
     * TODO: slip in the format parameter in a more elegant fashion
     */
    var pointsUrl = currentScript.data("pointsUrl") + '?format=json';
    var pointsBestUrl = currentScript.data("pointsBestUrl") + '?format=json';

    /**
     * Stores the exercise data loaded via ajax call
     */
    let _exercises;

    /**
     * Stores the usertags data loaded via ajax call
     */
    let _usertags = [];

    /**
     * Stores all difficulty levels of current course instance
     * with an array of exercise ids belonging to that difficulty level
     * { difficulty_level(str): [exercise_id(int)] }
     */
    let _difficulties = {};

    /**
     * Difficulty levels lookup table in reverse (for performance),
     * i.e. from exercise id to difficulty level
     * { exercise_id(int): difficulty_level(str) }
     */
    let _reverseDifficulties = {};

    /**
     * Difficulty levels present in the user-filtered data
     * [difficulty_level(str)]
     */
    let _activeDifficulties = [];

    /**
     * Global to store the currently visible summary item ids as strings
     * [summary_item(str)]
     */
    let _activeSummaryItems = [];

    /**
     * Counter identifying the newest student data request issued by
     * loadStudentData(). Only the response of the newest request rebuilds the
     * table. Without this, two options clicked in quick order (for instance
     * "Include unofficial points" and "Include unconfirmed points") could both
     * rebuild the table, and the response that happened to arrive last - not
     * necessarily the one matching the checkboxes - would be displayed.
     */
    let _dataLoadId = 0;

    /**
     * The pending requests of the newest student data load, so that a newer
     * load can abandon them instead of letting them rebuild the table later.
     */
    let _dataLoadRequests = [];

    /**
     * Enum for _displayMode
     */
    const dm = { DIFFICULTY: 1, MODULE: 2, EXERCISE: 3 }

    /**
     * We need a string version of the enum when creating a css class name
     */
    const dmRev = { 1: 'difficulty', 2: 'module', 3: 'exercise' }

    /**
     * Global to store the current display mode: difficulty, module, or exercise
     * This is implemented as enum for better performance, but probably does
     * not save that many ms compared to using a string index.
     */
    let _displayMode = dm.DIFFICULTY;

    /**
     * The DataTables jQuery plugin instance is stored here. This is actually used only
     * when reloading data from backend due to toggling official/unofficial points, while
     * most of the code uses dtVar which gets defined in the initComplete callback of DataTables.
     */
    var dtApi;

    /**
     * The API of the table that is currently shown. It is defined by the initComplete
     * callback of DataTables and taken away by loadStudentData when the table is
     * destroyed, because the callbacks scheduled earlier than that - the debounced
     * searches above all - must not use the API of a table that no longer exists.
     */
    var dtVar;

    /**
     * Can the table API still be used? Everything that runs later than the click that
     * reloaded the data - the debounced column searches, the debounced summary update of
     * the global search box, and the initial view of a table whose translation file is
     * still being fetched - has to ask this before touching the table. Using a destroyed
     * table throws an exception inside DataTables, which leaves the page with an empty
     * table and no way to fill it without reloading the page.
     */
    function tableIsAlive() {
        return dtVar !== undefined && $.fn.dataTable.isDataTable('#table-points');
    }

    /**
     * The search filter of the "Show only students with submissions" checkbox, while it is
     * active. The filters of DataTables are stored in an array shared by all tables, so the
     * function is kept here to make sure that the right one is removed when the checkbox is
     * unticked or the filters are reset: removing the last filter of the array would remove
     * a filter added by something else and leave ours behind.
     */
    var _withSubmissionsFilter;

    /**
     * The search filter that compares the points of a row with the values typed into the
     * search boxes of the points columns. A new copy of it is added whenever the table is
     * built, so the copy of the destroyed table has to be removed with it.
     */
    var _pointsRangeFilter;

    /**
     * Due to issues with getting the DataTables custom search work with dynamic columns,
     * we keep the points columns search values in this object. The custom search plugin
     * compares each active column with the data value for each row.
     */
    var colSearchVals = {};

    /**
     * Summary row enumerations, faster to evaluate than string indices so why not
     */
    const sv = {
        TOTAL_SUBS: 1,
        AVG_SUBS_PER_STUD: 2,
        MAX_SUBS: 3,
        STUDS_WITH_SUBS: 4,
        STUDS_WITH_MAX_POINTS: 5,
        AVG_PTS_PER_STUD: 6,
        MAX_PTS: 7
    }

    const percentOfTotalTooltip = "The percentage indicates the distribution of the total."
    /**
     * A look-up table of summary rows available for the user to select
     *
     * TITLE   defines the row header text in table
     * ROW     defines the order these are presented in the table
     * INITVAL is either an integer for integer-valued properties,
     *         empty array for array variables that are combined as unions
     *         and array with a string for array variables combined as intersections
     */
    const summaries = {
        [sv.TOTAL_SUBS]: {
            TITLE: "Total submissions",
            TOOLTIP: "Total number of submissions. Calculates all student submission counts together.",
            PERCENTAGE_TOOLTIP: percentOfTotalTooltip,
            ROW: 0,
            INITVAL: 0
        },
        [sv.AVG_SUBS_PER_STUD]: {
            TITLE: "Average submissions per student with submissions",
            TOOLTIP: (
                "How many submissions a single student has used on the assignment or group of assignments on average. " +
                "Only accounts for students with one or more submissions."
            ),
            PERCENTAGE_TOOLTIP: percentOfTotalTooltip, // should be replaced if the percentage calculation is changed
            ROW: 1,
            INITVAL: 0
        },
        [sv.MAX_SUBS]: {
            TITLE: "Maximum submissions",
            TOOLTIP: "Maximum number of available submissions for the assignment or group of assignments.",
            PERCENTAGE_TOOLTIP: percentOfTotalTooltip,
            ROW: 2,
            INITVAL: 0
        },
        [sv.STUDS_WITH_SUBS]: {
            TITLE: "Students with submissions",
            TOOLTIP: "Number of students that have one or more assignment submissions.",
            PERCENTAGE_TOOLTIP: percentOfTotalTooltip, // should be replaced if the percentage calculation is changed
            ROW: 3,
            INITVAL: []
        },
        [sv.STUDS_WITH_MAX_POINTS]: {
            TITLE: "Students with max points",
            TOOLTIP: "Number of students that have received maximum points from the assignment or group of assignments.",
            ROW: 4,
            INITVAL: ['no_ex']
        },
        [sv.AVG_PTS_PER_STUD]: {
            TITLE: "Average points per student with submissions",
            TOOLTIP: (
                "Average points received for the assignment or group of assignments. " +
                "Only accounts for students with one or more submissions."
            ),
            PERCENTAGE_TOOLTIP: percentOfTotalTooltip, // should be replaced if the percentage calculation is changed
            ROW: 5,
            INITVAL: 0
        },
        [sv.MAX_PTS]: {
            TITLE: "Maximum points",
            TOOLTIP: "Maximum points for the assignment or group of assignments.",
            PERCENTAGE_TOOLTIP: percentOfTotalTooltip,
            ROW: 6,
            INITVAL: 0
        },
    }

    /**
     * The index of our "Tags" column (some operations depend on this)
     * TODO: make it better
     */
    const TAGS_COL_ID = 4;

    /**
     * The index of our "Total" column (some operations depend on this)
     * TODO: make it better
     */
    const TOTAL_COL_ID = 16;

    /**
     * Holds the contents of summary rows which are recreated from this data
     * on every DataTable redraw.
     */
    var summArray = [];
    for(var s in summaries) {
        summArray[s] = [];
    }

    /**
     * Save DOM references as constants for fewer jQuery lookups
     */
    const pointsTableRef = $('#table-points'); // Main points table
    // Initial selects to build multiselects from
    const moduleSelectRef = $("#module-selection");
    const exerciseSelectRef = $("#exercise-selection");
    // Summary Checkboxes and tag buttons references
    const summaryCheckboxesRef = $("input.summary-checkbox");
    const tagButtonsRef = $("button.tag-button");

    /**
     * Holds the selector for manipulating multiselect items
     * after they are added into the DOM
     */
    let multiSelectSelector;

    /**
     * Stores the getBoundingClientRect() result
     * (the initial Y-location of the data table headers).
     * Needed to make the headers remain visible when scrolling down.
     */
    let initialTableYOffset;

    /**
     * A debounce function from Underscore.js, taken from
     * https://davidwalsh.name/javascript-debounce-function
     * Used in some operations that we don't want to perform too often
     * with large tables, so the browser can keep up.
     */
    // Returns a function, that, as long as it continues to be invoked, will not
    // be triggered. The function will be called after it stops being called for
    // N milliseconds. If `immediate` is passed, trigger the function on the
    // leading edge, instead of the trailing.
    function debounce(func, wait, immediate) {
        var timeout;
        return function() {
            var context = this, args = arguments;
            var later = function() {
                timeout = null;
                if (!immediate) func.apply(context, args);
            };
            var callNow = immediate && !timeout;
            clearTimeout(timeout);
            timeout = setTimeout(later, wait);
            if (callNow) func.apply(context, args);
        };
    };

    /**
     * Search function for individual columns
     * This is made a separate function so it can be easily debounced
     * @param {number} col column to target the search to
     * @param {string} search string to search for
     */
    function bigColumnSearch(col,search) {
        if (!tableIsAlive()) return;
        dtVar.column(col).search(search);
        recalculateTable(); // draw() is called at the end of this
        $('th.col-' + col + '.sorting').find('input').focus(); // return focus to search box after searching
    }

    /**
     * Due to the complexity of recalculateTable, we debounce the point
     * columns' value searches so that in large courses the UI remains
     * responsive.
     */
    var recalculateTableDebounced = debounce(bigColumnSearch, 500);

    /**
     * The global "Search:" box of DataTables filters the rows on its own, without
     * going through any of the handlers of this page, which left the summary rows
     * describing the students that had been filtered out. The summary rows are
     * recalculated for it the same way and with the same debounce as the searches
     * of the point columns. The input is generated (and regenerated) by DataTables,
     * so the listener is delegated, and the table may be gone when the debounced
     * call is made because an option that reloads the data was clicked meanwhile.
     */
    var recalculateAfterGlobalSearch = debounce(function() {
        if (tableIsAlive()) {
            recalculateTable();
        }
    }, 500);
    $(document).on('keyup input change search',
            '#table-points_wrapper .dt-search input, #table-points_wrapper .dataTables_filter input',
            function() {
        recalculateAfterGlobalSearch();
    });

    /**
     * Removes the search filter of this page from `$.fn.dataTable.ext.search`. The filters
     * are shared by every DataTable of the page and stay there after a table has been
     * destroyed, so a filter that is added again needs this.
     */
    function removeSearchFilter(filter) {
        if (filter !== undefined) {
            const index = $.fn.dataTable.ext.search.indexOf(filter);
            if (index !== -1) {
                $.fn.dataTable.ext.search.splice(index, 1);
            }
        }
    }

    /**
     * Removes the search filter of the "Show only students with submissions" checkbox from
     * the filters shared by all DataTables instances, if it is active.
     */
    function removeWithSubmissionsFilter() {
        removeSearchFilter(_withSubmissionsFilter);
        _withSubmissionsFilter = undefined;
    }

    /**
     * Clears all search fields in column headers and DataTables internals
     */
    function clearSearch() {
        if (!tableIsAlive()) return;
        colSearchVals = {}; // clear our custom search columns bookkeeping
        $( 'thead#table-heading input').val(''); // clear column search box values
        // clear checked tag filters
        tagButtonsRef.children('span').removeClass('glyphicon-unchecked').removeClass('glyphicon-check').addClass('glyphicon-unchecked');
        $('.withsubs-checkbox').prop('checked', false); // clear "show only students with submissions" checkbox
        // Removing the filter is not done by the checkbox: setting it unchecked does not
        // run its change handler, so the table would go on hiding the students who have no
        // submissions although the checkbox now looks unused.
        removeWithSubmissionsFilter();
        $('div.filter-users input.tags-operator').first().prop('checked',true); // reset tags search operator to first option (AND)
        dtVar.search(''); // clear general DataTables search
        dtVar.columns().search(''); // clear ALL column-specific searches
        recalculateTableDebounced(); // finally refresh the table with no filtering
    }

    /**
     * Clears search fields related to dynamically generated columns
     */
     function clearPointsSearch() {
         if (!tableIsAlive()) return;
         // clear our custom search columns bookkeeping for dynamic columns
        /*const colSearchValsAsArray = Object.entries(colSearchVals);
        const staticColsArray = dtVar.columns('.static');
        colSearchVals = colSearchValsAsArray.filter(([key,val]) => staticColsArray.includes(key));*/
        colSearchVals = {}; // clear our custom search columns bookkeeping

        // clear column search boxes for non-text columns (the first three columns)
        $( 'thead#table-heading input').not('.textval').val('');
        // clear searches of points columns
        dtVar.columns('.points').search('');
        recalculateTableDebounced(); // finally refresh the table
    }

    /**
     * Does a search on the tags column based on the tag selections by user
     */
    function searchForSelectedTags() {
        if (!tableIsAlive()) return;
        let activeTags = [];
        tagButtonsRef.each(function() {
            //if($(this).children('span').hasClass('glyphicon-check')) activeTags.push(_reverseUsertags[$(this).data('tag-slug')]);
            if($(this).children('i').hasClass('bi-check-square')) activeTags.push($(this).data('tag-name'));
        })
        if($('input[name="tags-operator"]:checked').val() === 'and') {
            dtVar.column(TAGS_COL_ID).search(activeTags.join(" "), false, true );
        } else {
            dtVar.column(TAGS_COL_ID).search(activeTags.join("|"), true, false );
        }
        recalculateTableDebounced();
        //dtVar.draw();
    }


    /**
     * Recreates summary rows html and append it to the datatable header
     * based on which summary items are selected via checkboxes.
     * The API of the table that drew is passed by the caller: the callback of the first
     * draw of a table runs before the table has been stored into dtVar, and the API of the
     * previous table must not be used after it has been destroyed.
     */
    function recreateSummaryRows(api) {
        let rowStart = '<tr class="summaryitem">';
        let rowEnd = '</tr>';
        var tableheading = $('thead#table-heading');
        var newHeading = '';
        tableheading.find('tr.summaryitem').remove(); // Remove existing summary rows

        for(var i in _activeSummaryItems) {
            let cells = '';

            /**
             * TODO: This indexing is somewhat hacky, but at least at this time the sv enum
             * (1,2,3,..) is just off by one from summary row numbering (0,1,2,...)
             */
            let item = parseInt(_activeSummaryItems[i]) + 1;

            let header = (
                '<th class="stick-on-scroll indicator-heading table-info" colspan="2" ' +
                'data-bs-toggle="tooltip" data-container="body" title="' +
                _(summaries[item]['TOOLTIP']) +
                (summaries[item]['PERCENTAGE_TOOLTIP']
                    ? '\n' + _(summaries[item]['PERCENTAGE_TOOLTIP'])
                    : ''
                ) +
                '">' +
                _(summaries[item]['TITLE']) +
                '</th>'
            );

            var cols = api.columns('.' + dmRev[_displayMode]);

            for(var d in cols[0]) {
                if(summArray[item] !== undefined) {
                    // Only add cell if the column is currently visible
                    if(api.columns(cols[0][d]).visible()[0]) {
                        cells += '<td>' + summArray[item][cols.indexes()[d]] + '</td>';
                    }
                }
            }
            newHeading += (rowStart + header + '</td><td></td><td></td><td>' + summArray[item][TOTAL_COL_ID] + '</td>' + cells + rowEnd);
        }
        // Append all summary rows' html at once for better performance
        tableheading.append($(newHeading));
    }

    /**
     * Recalculates the whole datatable (row and column sums and summary rows)
     * when any of the filtering parameters or the display mode changes.
     * We keep track of summaries of each display mode separately, and finally
     * assign the calculated totals for the current displaymode.
     * As this function is ran each time we change the displaymode, we only
     * do calculations and assignments required for that mode.
     */
    function recalculateTable() {
        // The table may have been destroyed while this was scheduled by a debounce
        if (!tableIsAlive()) return;
        let selectedModules = moduleSelectRef.val();
        let selectedExercises = exerciseSelectRef.val();
        var pointsGrandTotal = 0;
        var pointsModuleTotal = [];

        /**
         * The summary rows the user has selected. The values calculated below are used
         * only by these rows (and by the averages derived from them), so nothing is
         * calculated for a row that is not shown. A summary row is recalculated also
         * when it is selected, so a value never goes stale.
         */
        const shownSummaries = {};
        for(var s in summaries) {
            shownSummaries[s] = _activeSummaryItems.includes(String(summaries[s].ROW));
        }
        // The submission counts of an exercise are needed by these rows only:
        const calcSubSums = shownSummaries[sv.TOTAL_SUBS] || shownSummaries[sv.AVG_SUBS_PER_STUD];
        // The points of an exercise are needed by these rows only:
        const calcPointSums = shownSummaries[sv.AVG_PTS_PER_STUD];
        // These rows need the list of the students that have submissions:
        const calcStudentsWithSubs = shownSummaries[sv.STUDS_WITH_SUBS]
            || shownSummaries[sv.AVG_SUBS_PER_STUD] || shownSummaries[sv.AVG_PTS_PER_STUD];
        // This row needs the list of the students that have received the maximum points:
        const calcStudentsWithMax = shownSummaries[sv.STUDS_WITH_MAX_POINTS];
        // Reading a column of the table materializes the value of every student, so the
        // columns are read once per exercise and only when their values are required.
        // The module columns always show the total points of each student in the module.
        const readSubsColumn = calcSubSums || calcStudentsWithSubs;
        const readPointsColumn = calcPointSums || calcStudentsWithMax || _displayMode === dm.MODULE;
        /**
         * The student ids of the rows that pass the current filters, in the same order as
         * the filtered column data. Reading the whole student id column per row would make
         * the calculation quadratic in the number of students.
         */
        const filteredStudentIds = (calcStudentsWithSubs || calcStudentsWithMax)
            ? dtVar.column(0, {search: 'applied'}).data()
            : null;

        /**
         * Initialize arrays to store total summaries. Some summaries need to keep
         * track of unique students, and are therefore initialized as arrays.
         */
        let tSummaries = [];
        for(var s in summaries) {
            if(summaries[s]['INITVAL'] === 0) {
                tSummaries[s] = summaries[s]['INITVAL'];
            } else {
                tSummaries[s] = [];
            }
        }

        // Initialize arrays to store module summaries
        let mSummaries = [];
        for(var s in summaries) {
            mSummaries[s] = [];
        }

        // Initialize arrays to store exercise summaries
        let eSummaries = [];
        for(var s in summaries) {
            eSummaries[s] = [];
        }

        if(_displayMode === dm.DIFFICULTY) {
            var pointsDifficultyTotal = [];
            var dSummaries = [];
            // Reset the active difficulties
            _activeDifficulties = [];
            // Initialize arrays to store summaries per difficulty level
            for(var s in summaries) {
                dSummaries[s] = [];
                for(diff in _difficulties) {
                    pointsDifficultyTotal[diff] = 0;
                    if(summaries[s]['INITVAL'] === 0) {
                        dSummaries[s][diff] = summaries[s]['INITVAL'];
                    } else {
                        dSummaries[s][diff] = (summaries[s]['INITVAL'].length > 0 ? ['no_ex'] : []);
                    }
                }
            }
        }

        // No need to go through modules, if no exercises selected
        if(selectedModules !== null && selectedExercises !== null) {
            // The main loop through all modules
            for(moduleIdx in _exercises) {
                var modId = _exercises[moduleIdx].id; // Unique module id
                pointsModuleTotal[modId] = 0;

                var moduleScores = []; // array of all students' cumulative points per module

                // Only take into account the modules currently selected from the menu
                if(selectedModules.includes('mod-m' + modId)) {
                    // Get the "physical" index id of this module in our datatable
                    var modIdx = dtVar.column('.mod-m' + modId).index();

                    /**
                     * Cannot assign the array values directly as these are passed by reference.
                     */
                    for(var s in summaries) {
                        if(summaries[s]['INITVAL'] === 0) {
                            mSummaries[s][modId] = summaries[s]['INITVAL'];
                        } else {
                            // Only init if empty array
                            if(summaries[s]['INITVAL'].length === 0) {
                                mSummaries[s][modId] = [];
                            }
                        }
                    }

                    // Only need to process exercises if there are some
                    if(_exercises[moduleIdx].exercises.length > 0) {

                        // Loop through the exercises in current module
                        for(exerciseIdx in _exercises[moduleIdx].exercises) {
                            var exId = _exercises[moduleIdx].exercises[exerciseIdx].id; // Unique exercise id

                            // Only take into account the exercises currently selected from the menu
                            if(selectedExercises.includes('ex-' + exId)) {
                                /**
                                 * Get the "physical" column index id on datatable for this exercise.
                                 * Note, that this is always required for filtering the table to calculate sums.
                                 */
                                var exIdx = dtVar.column('.ex-' + exId).index();

                                for(var s in summaries) {
                                    if(summaries[s]['INITVAL'] === 0) {
                                        eSummaries[s][exId] = summaries[s]['INITVAL'];
                                    } else {
                                        // Only initialize this if INITVAL array is zero-length
                                        if(summaries[s]['INITVAL'].length === 0) {
                                            eSummaries[s][exId] = [];
                                        }
                                    }
                                }

                                // Maximum submissions (constant, has been fetched from the exercises API)
                                var maxSubs = _exercises[moduleIdx].exercises[exerciseIdx].max_submissions;

                                // Maximum points (constant, has been fetched from the exercises API)
                                var maxPoints = _exercises[moduleIdx].exercises[exerciseIdx].max_points;

                                /**
                                 * The submission count column and the points column of this exercise,
                                 * excluding the rows filtered out by searching for string/tag. Both
                                 * columns are read from the datatable at most once here and reused for
                                 * all the sums and filters of this exercise. Note, that the submission
                                 * count column is always hidden in the datatable and used for
                                 * calculations only.
                                 */
                                const subsColumn = readSubsColumn
                                    ? dtVar.column(exIdx - 1, {search: 'applied'}).data()
                                    : null;
                                const pointsColumn = readPointsColumn
                                    ? dtVar.column(exIdx, {search: 'applied'}).data()
                                    : null;

                                // A sum of the submission count column of this exercise
                                var totalSubs = subsColumn ? subsColumn.sum() : 0;

                                // A sum of the total points column of this exercise
                                var totalPoints = pointsColumn ? pointsColumn.sum() : 0;

                                /**
                                 * The visible students with submission count > 0, saved into an array
                                 * studentsWithSubs, and the amount to numStudentsWithSubs
                                 */
                                let studentsWithSubs = [];
                                let numStudentsWithSubs = 0;
                                if (subsColumn !== null && calcStudentsWithSubs) {
                                    for (let i = 0; i < subsColumn.length; i++) {
                                        if (subsColumn[i] > 0) {
                                            studentsWithSubs.push(filteredStudentIds[i]);
                                        }
                                    }
                                    numStudentsWithSubs = studentsWithSubs.length;
                                }

                                /**
                                 * Calculate the submission averages based on the previous filtering operations
                                 */
                                let avgSubsPerStudent;
                                let avgPointsPerStudentWithSubs;
                                if(numStudentsWithSubs > 0) {
                                    avgSubsPerStudent = parseFloat((totalSubs / numStudentsWithSubs).toFixed(2));
                                    avgPointsPerStudentWithSubs = parseFloat((totalPoints / numStudentsWithSubs).toFixed(2));
                                    // Also add points to the module total
                                    pointsModuleTotal[modId] += totalPoints;
                                } else {
                                    avgSubsPerStudent = 0;
                                    avgPointsPerStudentWithSubs = 0;
                                }

                                /**
                                 * The visible students who received exactly the maximum points of this
                                 * exercise, saved into maxPointsStudents array. maxPointsStudentsSet is
                                 * the same set for fast lookups when intersecting with other sets of
                                 * students.
                                 */
                                let maxPointsStudents = [];
                                const maxPointsStudentsSet = new Set();
                                if(maxPoints > 0) {
                                    if(calcStudentsWithMax) {
                                        for (let i = 0; i < pointsColumn.length; i++) {
                                            if (pointsColumn[i] === maxPoints) {
                                                maxPointsStudents.push(filteredStudentIds[i]);
                                                maxPointsStudentsSet.add(filteredStudentIds[i]);
                                            }
                                        }
                                    }
                                    studentsWithMaxPoints = maxPointsStudents;
                                } else {
                                    studentsWithMaxPoints = [];
                                    // If no max points in this exercise, no max points for the module, either
                                    mSummaries[sv.STUDS_WITH_MAX_POINTS][modId] = [];
                                }

                                /**
                                 * If exercise mode chosen from GUI, put the per-exercise stats in place to datatable.
                                 * Note, that exercise points are always calculated as they are required in other modes.
                                 */
                                if(_displayMode === dm.EXERCISE) {
                                    // Fill in the summary cells for this exercise
                                    summArray[sv.MAX_SUBS][exIdx] = maxSubs;
                                    summArray[sv.MAX_PTS][exIdx] = maxPoints;
                                    summArray[sv.TOTAL_SUBS][exIdx] = totalSubs;
                                    summArray[sv.AVG_SUBS_PER_STUD][exIdx] = avgSubsPerStudent;
                                    summArray[sv.AVG_PTS_PER_STUD][exIdx] = avgPointsPerStudentWithSubs;
                                    summArray[sv.STUDS_WITH_SUBS][exIdx] = numStudentsWithSubs;
                                    summArray[sv.STUDS_WITH_MAX_POINTS][exIdx] = studentsWithMaxPoints.length;
                                }

                                /**
                                 * If module mode chosen from GUI, calculate the per-module stats
                                 * and put them in place to datatable.
                                 */
                                if(_displayMode === dm.MODULE) {
                                    // Calculate per module total points for students

                                    // First assignment for a module
                                    if(!moduleScores.length) {
                                        moduleScores = pointsColumn;
                                    } else {
                                        // If we already have points from exercises of this module, sum points by student
                                        var sum = pointsColumn
                                        .map(function (num, idx) {
                                            return num + moduleScores[idx];
                                        });
                                        moduleScores = sum; // TODO: assign by value?????
                                    }

                                    // Add the maximum submissions of this exercise to module totals
                                    mSummaries[sv.MAX_SUBS][modId] += maxSubs;
                                    // Add the maximum points of this exercise to module totals
                                    mSummaries[sv.MAX_PTS][modId] += maxPoints;
                                    // Add the total submissions of this exercise to module totals
                                    mSummaries[sv.TOTAL_SUBS][modId] += totalSubs;

                                    // Only count distinct students for the module stats
                                    if(studentsWithSubs.length > 0) {
                                        // The set holds the students already added to this union, because searching the
                                        // array per student would make the calculation quadratic in the number of students.
                                        const union = mSummaries[sv.STUDS_WITH_SUBS][modId];
                                        const added = union.added || (union.added = new Set(union));
                                        studentsWithSubs.forEach(value => {
                                            if(!added.has(value)) {
                                                added.add(value);
                                                union.push(value);
                                            }
                                        });
                                    }

                                    /**
                                     * Calculate the total students with max points for the current module.
                                     * If this is the first exercise of this module, initialize the students array
                                     * and if there are students with maximum points, add them into it
                                     */
                                    if(mSummaries[sv.STUDS_WITH_MAX_POINTS][modId] === undefined) {
                                        mSummaries[sv.STUDS_WITH_MAX_POINTS][modId] = [];
                                        if(maxPointsStudents.length > 0) {
                                            maxPointsStudents.forEach(value => {
                                                mSummaries[sv.STUDS_WITH_MAX_POINTS][modId].push(value);
                                            });
                                        }
                                    } else {
                                        // Only proceed if there are still candidates for full points for this module
                                        if(mSummaries[sv.STUDS_WITH_MAX_POINTS][modId].length > 0) {
                                            if(maxPointsStudents.length > 0) {
                                                // Remove any students from the existing list who don't have max points from this exercise
                                                var intersectionArray = mSummaries[sv.STUDS_WITH_MAX_POINTS][modId].filter(function(n) {
                                                    return maxPointsStudentsSet.has(n);
                                                });
                                                mSummaries[sv.STUDS_WITH_MAX_POINTS][modId] = intersectionArray;
                                            } else {
                                                // No full points from this exercise, remove all candidates
                                                mSummaries[sv.STUDS_WITH_MAX_POINTS][modId] = [];
                                            }
                                        }
                                    }
                                }

                                /**
                                 * If difficulty mode chosen from GUI, calculate the per-difficulty stats.
                                 */
                                if(_displayMode === dm.DIFFICULTY) {
                                    // Get the difficulty level of current exercise
                                    const exDifficulty = _exercises[moduleIdx].exercises[exerciseIdx].difficulty;
                                    if(!_activeDifficulties.includes(exDifficulty)) {
                                        _activeDifficulties.push(exDifficulty);
                                    }
                                    pointsDifficultyTotal[exDifficulty] += parseInt(totalPoints);

                                    // Summaries that are simple sums of values
                                    dSummaries[sv.TOTAL_SUBS][exDifficulty] += totalSubs;
                                    dSummaries[sv.MAX_SUBS][exDifficulty] += maxSubs;
                                    dSummaries[sv.MAX_PTS][exDifficulty] += maxPoints;

                                                                    /**
                                     * Calculate the total students with max points for the current module.
                                     * If this is the first exercise of this module, initialize the students array
                                     * and if there are students with maximum points, add them into it
                                     */
                                    if(dSummaries[sv.STUDS_WITH_MAX_POINTS][exDifficulty].includes('no_ex')) {
                                        dSummaries[sv.STUDS_WITH_MAX_POINTS][exDifficulty] = [];
                                        if(maxPointsStudents.length > 0) {
                                            maxPointsStudents.forEach(value => {
                                                dSummaries[sv.STUDS_WITH_MAX_POINTS][exDifficulty].push(value);
                                            });
                                        }
                                    } else {
                                        // Only proceed if there are still candidates for full points for this difficulty
                                        if(dSummaries[sv.STUDS_WITH_MAX_POINTS][exDifficulty].length > 0) {
                                            if(maxPointsStudents.length > 0) {
                                                // Remove any students from the existing list who don't have max points from this exercise
                                                var intersectionArray = dSummaries[sv.STUDS_WITH_MAX_POINTS][exDifficulty].filter(function(n) {
                                                    return maxPointsStudentsSet.has(n);
                                                });
                                                dSummaries[sv.STUDS_WITH_MAX_POINTS][exDifficulty] = intersectionArray;
                                            } else {
                                                // No full points from this exercise, remove all candidates
                                                dSummaries[sv.STUDS_WITH_MAX_POINTS][exDifficulty] = [];
                                            }
                                        }
                                    }

                                    // Students with submissions: create union of all distinct students
                                    if(studentsWithSubs.length > 0) {
                                        // The set holds the students already added to this union, because searching the
                                        // array per student would make the calculation quadratic in the number of students.
                                        const union = dSummaries[sv.STUDS_WITH_SUBS][exDifficulty];
                                        const added = union.added || (union.added = new Set(union));
                                        studentsWithSubs.forEach(value => {
                                            if(!added.has(value)) {
                                                added.add(value);
                                                union.push(value);
                                            }
                                        });
                                    }
                                }

                                /**
                                 * Calculate total summaries (regardless of mode)
                                 */
                                tSummaries[sv.MAX_SUBS] += maxSubs;
                                tSummaries[sv.MAX_PTS] += maxPoints;
                                tSummaries[sv.TOTAL_SUBS] += totalSubs;

                                if(tSummaries[sv.STUDS_WITH_SUBS] === undefined) {
                                    tSummaries[sv.STUDS_WITH_SUBS] = [];
                                }
                                if(studentsWithSubs.length > 0) {
                                    // The set holds the students already added to this union, because searching the
                                    // array per student would make the calculation quadratic in the number of students.
                                    const union = tSummaries[sv.STUDS_WITH_SUBS];
                                    const added = union.added || (union.added = new Set(union));
                                    studentsWithSubs.forEach(value => {
                                        if(!added.has(value)) {
                                            added.add(value);
                                            union.push(value);
                                        }
                                    });
                                }

                                //console.log('done with exercise ' + exId + ' of module ' + modId);
                            }
                        }

                    // Need to clear the students array from 'no_ex' if no exercises found for this module
                    } else {
                        mSummaries[sv.STUDS_WITH_MAX_POINTS][modId] = ['no_ex'];
                    }

                    /**
                     * Put the calculated module summaries in place to datatable, if in module mode
                     */
                    if(_displayMode === dm.MODULE && modIdx > 0) {

                        /**
                         * Calculate averages for this module
                         */
                        if(mSummaries[sv.STUDS_WITH_SUBS][modId].length > 0) {
                            mSummaries[sv.AVG_SUBS_PER_STUD][modId] = parseFloat((mSummaries[sv.TOTAL_SUBS][modId] / mSummaries[sv.STUDS_WITH_SUBS][modId].length).toFixed(2));
                        } else mSummaries[sv.AVG_SUBS_PER_STUD][modId] = 0;

                        if(mSummaries[sv.STUDS_WITH_SUBS][modId].length > 0) {
                            mSummaries[sv.AVG_PTS_PER_STUD][modId] = parseFloat((pointsModuleTotal[modId] / mSummaries[sv.STUDS_WITH_SUBS][modId].length).toFixed(2));
                        } else mSummaries[sv.AVG_PTS_PER_STUD][modId] = 0;

                        // Put per-module sums in place to datatable
                        if(moduleScores[0] !== undefined) {
                            // Get rows which are currently visible (matching the search parameters)
                            const rows = dtVar.rows({search: 'applied'}).indexes();
                            dtVar.column(modIdx,{search: 'applied'})
                                .data()
                                .each(function(value, index) {
                                    dtVar.cell(rows[index],modIdx).data(moduleScores[index]);
                                });
                        }

                        for(var s in summaries) {
                            if(summaries[s]["INITVAL"] === 0) {
                                if(mSummaries[s][modId] === undefined) mSummaries[s][modId] = 0;
                                // Init value is integer, use the value directly
                                summArray[s][modIdx] = mSummaries[s][modId];
                            } else {
                                // Init value is array, use the array size
                                if(mSummaries[s][modId] === undefined) {
                                    mSummaries[s][modId] = [];
                                    summArray[s][modIdx] = 0;
                                } else {
                                    if(mSummaries[s][modId].includes('no_ex')) {
                                        summArray[s][modIdx] = 0;
                                    } else {
                                        summArray[s][modIdx] = mSummaries[s][modId].length;
                                    }
                                }
                            }
                        }
                    }
                }
                pointsGrandTotal += pointsModuleTotal[modId];
            } // End loop for each module
        }
        /**
         * Do the difficulty stuff if in this mode
         */
        if(_displayMode === dm.DIFFICULTY) {

            /**
             * First calculate averages for each difficulty
             */
            for(var d in _difficulties) {
                if(dSummaries[sv.STUDS_WITH_SUBS][d].length > 0) {
                    dSummaries[sv.AVG_SUBS_PER_STUD][d] = parseFloat((dSummaries[sv.TOTAL_SUBS][d] / dSummaries[sv.STUDS_WITH_SUBS][d].length).toFixed(2));
                } else dSummaries[sv.AVG_SUBS_PER_STUD][d] = 0;

                if(dSummaries[sv.STUDS_WITH_SUBS][d].length > 0) {
                    dSummaries[sv.AVG_PTS_PER_STUD][d] = parseFloat((pointsDifficultyTotal[d] / dSummaries[sv.STUDS_WITH_SUBS][d].length).toFixed(2));
                } else dSummaries[sv.AVG_PTS_PER_STUD][d] = 0;
            }

            /**
             * Then put the calculated difficulty summaries in place to datatable
             */
            for(var d in _difficulties) {
                const diffIdx = dtVar.column('.diff-' + d).index(); // difficulty index id in datatable
                if(diffIdx > 0) {
                    for(var s in summaries) {
                        if(summaries[s]["INITVAL"] === 0) {
                            if(dSummaries[s][d] === undefined) dSummaries[s][d] = 0;
                            // Init value is integer, use the value directly
                            summArray[s][diffIdx] = dSummaries[s][d];
                        } else {
                            // Init value is array, use the array size
                            if(dSummaries[s][d] === undefined) {
                                dSummaries[s][d] = [];
                                summArray[s][diffIdx] = 0;
                            } else {
                                summArray[s][diffIdx] = dSummaries[s][d].length;
                            }
                        }
                    }
                }
            }
        }

        /**
         * Calculate the total students with max points for all items, depending on mode.
         */
        tSummaries[sv.STUDS_WITH_MAX_POINTS] = ['no_ex'];

        if(_displayMode === dm.MODULE) {
            for(var m in mSummaries[sv.STUDS_WITH_MAX_POINTS]) {
                if(tSummaries[sv.STUDS_WITH_MAX_POINTS].length > 0) {
                    // If this module had exercises, it needs to be counted for totals
                    if(!mSummaries[sv.STUDS_WITH_MAX_POINTS][m].includes('no_ex')) {
                        // Remove any students from the existing list who don't have max points from this exercise
                        var intersectionArray = mSummaries[sv.STUDS_WITH_MAX_POINTS][m].filter(function(n) {
                            return tSummaries[sv.STUDS_WITH_MAX_POINTS].indexOf(n) !== -1;
                        });
                        tSummaries[sv.STUDS_WITH_MAX_POINTS] = intersectionArray;
                    }
                }
            }
        }

        /**
         * Handle the case where no exercises were processed (=> show 0 students with max points)
         */
        if(tSummaries[sv.STUDS_WITH_MAX_POINTS].includes('no_ex')) {
            tSummaries[sv.STUDS_WITH_MAX_POINTS] = [];
        };

        /**
         * Calculate total averages
         */
        tSummaries[sv.AVG_SUBS_PER_STUD] = (tSummaries[sv.STUDS_WITH_SUBS].length > 0 ? parseFloat((tSummaries[sv.TOTAL_SUBS] / tSummaries[sv.STUDS_WITH_SUBS].length).toFixed(2)) : 0);
        tSummaries[sv.AVG_PTS_PER_STUD] = (tSummaries[sv.STUDS_WITH_SUBS].length > 0 ? parseFloat((pointsGrandTotal / tSummaries[sv.STUDS_WITH_SUBS].length).toFixed(2)) : 0);

        /**
         * Put the calculated totals in place to datatable, regardless of mode
         */
        const componentCols = dtVar.columns('.' + dmRev[_displayMode])[0];
        // Number of students matching the current filters, used as the denominator of the
        // percentages of the student count summaries
        const visibleStudentCount = dtVar.rows({search: 'applied'})[0].length;
        for(var s in summaries) {
            if(summaries[s]["INITVAL"] === 0) {
                if(tSummaries[s] === undefined) tSummaries[s] = 0;
                // Init value is integer, use the value directly
                summArray[s][TOTAL_COL_ID] = tSummaries[s];
            } else {
                // Init value is array, use the array size
                if(tSummaries[s] === undefined) {
                    tSummaries[s] = [];
                    summArray[s][TOTAL_COL_ID] = 0;
                } else {
                    if(tSummaries[s].includes('no_ex')) {
                        summArray[s][TOTAL_COL_ID] = 0;
                    } else {
                        summArray[s][TOTAL_COL_ID] = tSummaries[s].length;
                    }
                }
            }
            /**
             * Calculate percentages of total for the summary columns
             */
            for(var c in componentCols) {
                const compVal = summArray[s][componentCols[c]];
                let totalVal;
                if(s === sv.STUDS_WITH_MAX_POINTS || s === sv.STUDS_WITH_SUBS) {
                    totalVal = visibleStudentCount;
                } else {
                    totalVal = summArray[s][TOTAL_COL_ID];
                }
                const ratio = totalVal > 0 ? parseFloat(compVal * 100 / totalVal).toFixed(2) : 0;
                //console.log(ratio);
                if(ratio > 0) {
                    summArray[s][componentCols[c]] = compVal + '<div class="ratio">' + ratio + '</div>';
                }
            };
        }

        /**
         * Hide all columns and then show the currently active ones, depending on display mode
         */
        dtVar.columns('.module').visible( false,false );
        dtVar.columns('.exercise').visible( false,false );
        dtVar.columns('.difficulty').visible( false,false );

        switch(_displayMode) {
            case dm.DIFFICULTY:
                _activeDifficulties.forEach(function(value) {
                    dtVar.columns('.difficulty.diff-' + value ).visible( true,false );
                });
                break;
            case dm.EXERCISE:
                if(selectedExercises !== null) {
                    selectedExercises.forEach(function(value) {
                        dtVar.columns( '.exercise.' + value  ).visible( true,false );
                    });
                }
                break;
            case dm.MODULE:
                if(selectedModules !== null) {
                    selectedModules.forEach(function(value) {
                        // We don't want to show modules with no exercises even if selected
                        let moduleId = parseInt(value.replace('mod-m',''));
                        if(moduleId > 0) {
                            let moduleInfo =_exercises.find((x) => x.id === moduleId);
                            if(moduleInfo.exercises.length > 0) {
                                dtVar.columns( '.module.' + value  ).visible( true,false );
                            }
                        }
                    });
                }
                break;
        }

        // Force table width to match the currently visible columns
        // see https://stackoverflow.com/questions/5109831/how-to-resize-a-jquery-datatable-after-hiding-columns
        pointsTableRef.width("99%");

        // Finally redraw table
        dtVar.draw();
    }

    /**
     * Change display mode (difficulty, module or exercise view)
     * @param {string} newMode display mode to change to
     */
    window.changeDisplayMode = function(newMode) {
        if (!tableIsAlive()) return;
        if(newMode != _displayMode) {
            // Clear existing points column searches to not confuse user with hidden search options
            // (do not clear searches in student id, name or tags fields)
            for(var i in colSearchVals) {
                dtVar.columns(i).search('');
            }
            colSearchVals = {};
            $( 'thead#table-heading input.numval').val('');
            // Scroll table sideways to starting position in case we have fewer columns to display than before
            $("#table-points-div").scrollLeft(0);
            _displayMode = newMode;
        }

        changeExerciseSelection();
    }

    /**
     * Return html for tags separated with pipe (|) characters
     * @param {array} tags array of tags to use
     * @returns parsed html string for user tags display
     */
    function userTagsToHTML(tags) {
        if(tags.length) {
            let html = '';
            tags.split('|').forEach(function(tag) {
                html += '<span class="colortag colortag-active badge" style="color: ' + _usertags[tag].font_color + '; background-color: ' + _usertags[tag].color + '; margin-right: 5px;">' + _usertags[tag].name + '</span>';
            })
            return html;
        } else return '';
    }

    /**
     * Things to do when user makes changes in the modules popup menu
     */
    function changeModuleSelection() {
        // Show all popup-selected modules and assignments and hide unselected ones
        const selectedModules = moduleSelectRef.find('option:selected');
        const nonSelectedModules = moduleSelectRef.find('option').filter(function() {
            return !$(this).is(':selected');
        });

        selectedModules.each(function() {
            let showModuleClass = '.' + $(this).val();
            multiSelectSelector.find(showModuleClass).removeClass("d-none disabled");
            multiSelectSelector.find(showModuleClass).prop("selected", true);
            exerciseSelectRef.find(showModuleClass).prop("selected", true);
            if(_displayMode === dm.MODULE) {
                dtVar.columns( showModuleClass ).visible( true,false );
            }
        });

        nonSelectedModules.each(function() {
            let hideModuleClass = '.' + $(this).val();
            multiSelectSelector.find(hideModuleClass).addClass("d-none disabled");
            multiSelectSelector.find(hideModuleClass).prop("selected", false);
            exerciseSelectRef.find(hideModuleClass).prop("selected", false);
        });
        exerciseSelectRef.multiselect('refresh');

        changeExerciseSelection();
    }

    /**
     * Things to do when user makes changes in the exercises popup menu
     */
    function changeExerciseSelection() {
        // If we have changed the selected exercises, we need to clear any filters for
        // dynamically generated columns, as these may no longer give correct results
        clearPointsSearch();
        // Nothing much here, just refresh the table
        pointsTableRef.width('99%');
        recalculateTable();
    }

    /* TODO: Use better logic for translations.
     * Currently only some translations wait for aplus:translation-ready and most of them do not,
     * since the translations become available during the script.
     */

        /*
     * Multiselect button text
     * This is copied from TableExport plugin source code
     * and changed for translations and nothing else.

     * https://github.com/davidstutz/bootstrap-multiselect/blob/master/dist/js/bootstrap-multiselect.js
     */
    let buttonText = function(options, select) {
        if (this.disabledText.length > 0
                && (select.prop('disabled') || (options.length === 0 && this.disableIfEmpty)))  {

            return this.disabledText;
        }
        else if (options.length === 0) {
            return _("None selected");
        }
        else if (this.allSelectedText
                && options.length === $('option', $(select)).length
                && $('option', $(select)).length !== 1
                && this.multiple) {

            if (this.selectAllNumber) {
                return _("All selected") + ' (' + options.length + ')';
            }
            else {
                return _("All selected");
            }
        }
        else if (this.numberDisplayed !== 0 && options.length > this.numberDisplayed) {
            return options.length + ' ' + _("selected");
        }
        else {
            let selected = '';
            let delimiter = this.delimiterText;

            options.each(function() {
                let label = ($(this).attr('label') !== undefined) ? $(this).attr('label') : $(this).text();
                selected += label + delimiter;
            });

            return selected.substring(0, selected.length - this.delimiterText.length);
        }
    }

    /**
     * Parse the search string of points column headers
     * @param {string} input user-typed string to search for
     * @returns
     */
    function parsePointsSearchVal(input) {
        if(input.length > 1) {
            var val = input.split('>');

            if (val.length === 2) {
                return ['>',val[1]];
            }

            val = input.split('<');

            if (val.length === 2) {
                return ['<',val[1]];
            }
        }
        // Plain value
        return [null, input];
    }

    /**
     * Add search fields to each header row (excluding the always hidden cols
     * containing submission counts and other helper columns).
     */
    function addHeaderSearchInputs() {
        $('#table-points thead tr:eq(0) th').not('.always-hidden').each( function (i) {
            /**
             * We need to find the column index with 'always-hidden' columns skipped.
             * Since this is not provided us, let's dig it from the column header
             * where the current search box lives.
             * TODO: Find a better way to do this
             */
            var realIndex = 0;
            const colClasses = $(this)[0].className.split(/\s+/);
            idx = colClasses.findIndex(function(item) { return item.startsWith('col-') });
            if(idx > -1) {
                realIndex = colClasses[idx].split('-')[1];
            }

            if(realIndex < TOTAL_COL_ID) {
                /**
                 * Create column search boxes for other than points columns
                 */
                $(this).append( '<br><input type="text" class="form-control-sm input textval" style="z-index: 4" placeholder="' + _("Search") + '" />' );
                $( 'input.textval', this ).on( 'keyup change clear', function () {
                    if ( dtVar.column(realIndex).search() !== this.value ) {
                        recalculateTableDebounced(realIndex, this.value);
                    }
                } );
            } else {
                /**
                 * Create search boxes for points columns
                 */
                $(this).append( '<br><input type="text" class="form-control-sm input numval" placeholder="' + _("Search") + '" />' );
                $( 'input.numval', this ).on('keyup change clear', function () {
                    if(this.value === '') delete colSearchVals[realIndex];
                    else colSearchVals[realIndex] = parsePointsSearchVal(this.value);
                    recalculateTableDebounced(realIndex, '');
                });
            }
            // Prevent resorting when clicking the search box
            $( 'input', this ).click(function(e) {
                e.stopPropagation();
            });
        });
    }


    /**
     * Loads new data on page load, and when "Show only official points" checkbox clicked
     * @param {*} show_unofficial
     */
    function loadStudentData(show_unofficial, show_unconfirmed, ignore_last_grading_mode) {
        if(show_unofficial == undefined) {
            show_unofficial = $('input.unofficial-checkbox').prop('checked')
        }
        if(show_unconfirmed == undefined) {
            show_unconfirmed = $('input.unconfirmed-checkbox').prop('checked')
        }
        if(ignore_last_grading_mode == undefined) {
            ignore_last_grading_mode = $('#ignore-last-mode-checkbox').prop('checked');
        }

        // Destroy old data table if it exists
        // Also multiselects and event handlers that will be recreated
        // Every widget is destroyed only if it actually exists: if an earlier
        // load was superseded while it was running, it has already destroyed
        // these, and destroying them again would throw an exception and leave
        // the page without a table at all.
        if(dtApi !== undefined) {
            // The table whose translation file is still being fetched has not finished
            // initializing, and destroying such a table fails inside DataTables. The table
            // is rebuilt from scratch when the new data arrives, so the failure is logged
            // and ignored instead of leaving the page without a table.
            if ($.fn.dataTable.isDataTable('#table-points')) {
                try {
                    dtApi.destroy();
                } catch (error) {
                    console.error("Destroying the points table failed.", error);
                }
            }
            // Nothing may use the API of the destroyed table any more. The callbacks that
            // were scheduled before this moment ask tableIsAlive() before using it.
            dtVar = undefined;
            if (moduleSelectRef.data('multiselect')) {
                moduleSelectRef.multiselect('destroy');
            }
            if (exerciseSelectRef.data('multiselect')) {
                exerciseSelectRef.multiselect('destroy');
            }
            moduleSelectRef.find('option').remove();
            exerciseSelectRef.find('option').remove();
            pointsTableRef.find('tr').remove();
            $('.filter-users button').off('click');
            $('#difficulty-exercises').tab('show');
        }
        let pUrl = pointsBestUrl;
        if (!ignore_last_grading_mode) pUrl = pointsUrl;
        if (show_unofficial) pUrl = pUrl + "&show_unofficial=true";
        if (show_unconfirmed) pUrl = pUrl + "&show_unconfirmed=true";
        // Abandon the requests of a previous load that is still running: they
        // would otherwise rebuild the table after this load, hiding the data
        // that matches the current checkboxes.
        _dataLoadRequests.forEach(function(xhr) {
            if (xhr && typeof xhr.abort === 'function') xhr.abort();
        });
        const loadId = ++_dataLoadId;
        const requests = [
            $.ajax(exercisesUrl),
            $.ajax(pUrl),
            $.ajax(usertagsUrl)
        ];
        _dataLoadRequests = requests;
        $.when(requests[0], requests[1], requests[2]).done(function(exerciseJson, pointsJson, userTags) {
            if (loadId !== _dataLoadId) {
                // A newer load has been started while this one was running,
                // so its response - not this one - is the one to be shown
                return;
            }
            _dataLoadRequests = [];
            userTags[0].results.forEach(function(entry) {
                if(entry.id === null) {
                    // TODO: usertags are rendered in an Aalto-specific way as there's no API to return them?
                    _usertags[entry.name.toLowerCase()] = {color: entry.color, font_color: entry.font_color, name: entry.name, slug: entry.slug};
                } else {
                    _usertags[entry.id] = {color: entry.color, font_color: entry.font_color, name: entry.name, slug: entry.slug};
                }
                // Just save the bare minimum for rendering at this point
            });

            /**
             * Builds HTML link to user profile for a table row, to be used as
             * renderer attribute in table setup
             * @param {*} data content shown in the table cell.
             * @param {*} type not used
             * @param {*} row results item currently being processed
             * @returns HTML string used in table cell
             */
            function renderParticipantLink(data, type, row) {
                // TODO: Get the link to students in a proper way
                const link = $('.menu-participants').attr('href');
                return (row['UserID'] > 0 ? '<a href="' + link + row['UserID'] + '">' + (!data ? '—' : data) + '</a>' : '');
            }

            let columns = [
                {data: "UserID", title: "UserID", className: "always-hidden col-0", type: "num", searchable: false},
                {data: "Email", name: "Email", title: "Email", className: "always-hidden col-1", type: "string", searchable: true},
                {data: "StudentID", title: _("Student ID"), type: "string", className: "student-id table-info stick-on-scroll col-2", render: renderParticipantLink},
                {data: "Name", title: _("Student name"), className: "student-name table-info stick-on-scroll col-3 ", type: "html", render: renderParticipantLink},
                {data: "Tags", title: _("Tags"), className: "tags col-4", render: function(data) { return userTagsToHTML(data); }, type: "html" },
                {data: "Organization", title: _("Organization"), className: "col-5", type: "string"},

                // SISU columns. These are only visible in SISU CSV.
                // Column headers must be exactly correct, and hence not translated.
                {data: "StudentID", title: "studentNumber", type: "string", className: "always-hidden sisu stick-on-scroll col-6"},
                {data: "Grade", title: "grade", className: "always-hidden sisu col-7", type: "string", defaultContent: ""},
                {data: "Credits", title: "credits", className: "always-hidden sisu col-8", type: "string", defaultContent: ""},
                {data: "AssessmentDate", title: "assessmentDate", className: "always-hidden sisu col-9", type: "string", defaultContent: ""},
                {data: "CompletionLanguage", title: "completionLanguage", className: "always-hidden sisu col-10", type: "string", defaultContent: ""},
                {data: "Comment", title: "comment", className: "always-hidden sisu col-11", type: "string", defaultContent: ""},
                {data: "AdditionalInfo-fi", title: "additionalInfo-fi", className: "always-hidden sisu col-12", type: "string", defaultContent: ""},
                {data: "AdditionalInfo-sv", title: "additionalInfo-sv", className: "always-hidden sisu col-13", type: "string", defaultContent: ""},
                {data: "AdditionalInfo-en", title: "additionalInfo-en", className: "always-hidden sisu col-14", type: "string", defaultContent: ""},

                {data: "Count", title: "Count", className: "col-15", visible: false, defaultContent: 0, type: "num"},
                {data: "Total", title: _("Total"), className: "points total col-16", defaultContent: 0, type: "num"}
            ];

            // Store exercises globally
            _exercises = exerciseJson[0].results;

            // Create select boxes for modules and exercises
            // Add the actual data columns for datatable
            // Add column numbers so these can be used when searching by column
            exerciseJson[0].results.forEach(function(module) {
                columns.push({data: 'm' + module.id + ' Count', title: 'm' + module.id + ' Count', className: "always-hidden col-" + columns.length + '"', type: "num", defaultContent: 0, searchable: false, visible: false});
                columns.push({data: 'm' + module.id + ' Total', title: module.display_name, className: 'points module ' + 'mod-m' + module.id + ' col-' + columns.length, type: "num", defaultContent: 0, visible: true});

                moduleSelectRef.append(
                    '<option value="mod-m' + module.id + '"'
                    + 'selected>'
                    + module.display_name
                    + '</option>'
                );
                if(module.exercises.length > 0) {
                    exerciseSelectRef.append(
                        '<optgroup class="mod-m' + module.id + '"'
                        + 'value="mod-m' + module.id + ' col-' + columns.length + '"'
                        + 'label="' + module.display_name + '"'
                        + '></optgroup'
                    );
                    module.exercises.forEach(function(exercise) {
                        columns.push({data: exercise.id + ' Count', title: exercise.id + ' Count', className: "always-hidden col-" + columns.length, type: "num", defaultContent: 0, searchable: false, visible: false});
                        columns.push({data: exercise.id + ' Total', title: exercise.display_name, className: 'points exercise ' + 'ex-' + exercise.id + ' col-' + columns.length, type: "num", defaultContent: 0, visible: true});
                        $("#exercise-selection > optgroup:last-child").append(
                            '<option data-mod-id="m' + module.id + '"'
                            + 'data-ex-id="' + exercise.id + '"'
                            + 'class="mod-m'+ module.id + '"'
                            + 'value="ex-'+ exercise.id + '"'
                            + 'selected>'
                            + exercise.display_name
                            + '</option>'
                        );
                        if(_difficulties[exercise.difficulty] !== undefined) {
                            _difficulties[exercise.difficulty].push(exercise.id);
                        } else {
                            _difficulties[exercise.difficulty] = [exercise.id];
                        }
                    })
                 }
            });

            // Create reverse lookup array for _difficulties (check difficulty by exercise id)
            for(let propName in _difficulties)
            {
                let numsArr = _difficulties[propName];
                numsArr.forEach(function(num){
                    _reverseDifficulties[num]=propName;
                });
            }

            // Add columns for difficulty levels. Empty difficulty is labeled as 'No difficulty' in the datatable
            if(Object.keys(_difficulties).length) {
                for(diff in _difficulties) {
                    columns.push({data: diff, title: (diff === '' ? _('No difficulty') : diff), className: 'points difficulty diff-' + diff + ' col-' + columns.length, type: "num", defaultContent: 0, visible: true});
                }
            }

            // Augment the raw points received from the API by
            // adding colums for modules/_difficulties and filling in missing zeroes
            pointsJson[0].forEach(function(points, index) {
                // Only fill in row if student has submissions, otherwise defaults to 0 by definition
                if(points['Count'] !== undefined) {
                    //let studentTotalSubmissions = 0;
                    let studentTotalPoints = 0;
                    let moduleTotalPoints = 0;
                    for(diff in _difficulties) {
                        points[diff] = 0;
                    }
                    for(moduleIdx in _exercises) {
                        let moduleSubmissions = 0;
                        moduleTotalPoints = 0;
                        const moduleId = _exercises[moduleIdx].id;
                        if(_exercises[moduleIdx].exercises.length > 0) {
                            for(exerciseIdx in _exercises[moduleIdx].exercises) {
                                const exId = _exercises[moduleIdx].exercises[exerciseIdx].id; // store exercise id for code readability

                                if(points[exId + ' Count'] === undefined) {
                                    // Fill out missing zero values
                                    points[exId + ' Count'] = 0;
                                    points[exId + ' Total'] = 0;
                                } else {
                                    if(points[exId + ' Total'] === undefined) {
                                        points[exId + ' Total'] = 0;
                                    }
                                    // Add exercise points and submissions to module totals
                                    moduleSubmissions += points[exId + ' Count'];
                                    moduleTotalPoints += points[exId + ' Total'];
                                    if(_reverseDifficulties[exId] !== undefined) {
                                        points[_reverseDifficulties[exId]] += points[exId + ' Total'];
                                    }
                                }
                            }
                        }
                        // Add submission count and points for module
                        points['m' + moduleId + ' Count'] = 0;
                        points['m' + moduleId + ' Total'] = 0;
                        //studentTotalSubmissions += moduleSubmissions;
                        studentTotalPoints += moduleTotalPoints;
                    }
                }
            });

            /**
             * If the body has class 'lang-fi', use the Finnish translation for DataTables
             */
            pageLanguageUrl = $('body').hasClass('lang-fi') ? 'https://cdn.datatables.net/plug-ins/2.2.1/i18n/fi.json' : '';

            /**
             * Removes HTML from Tags and Name columns.
             * The tags column needs special treatment as we need to replace
             * the html tags with commas for exporting. Also Name column needs HTML cleanup.
             * The regexp takes any number of consecutive tags and converts them into a single comma.
             * After that, the first and last commas are sliced away.
             */
            function removeHtmlFromColumns( data, row, column, node ) {
                if (typeof(data) === "string") {
                    // Column 4 is expected to be the Tags column
                    // The other HTML - rendered columns (name, studentID)
                    // are just cleaned up of HTML
                    return column === 4 ?
                    data.replace( /(<[^>]*>)+/g, ',' ).slice(1,-1) :
                    $.fn.dataTable.util.stripHtml(data);
                }
                else return data;
            }

            /**
             * Define common options for DataTables buttons (CSV, Copy, Excel), as they all use the
             * same logic and export only visible columns.
             */
            var buttonCommon = {
                exportOptions: {
                    columns: ['Email:name', ':visible'],
                    format: {
                        body: removeHtmlFromColumns
                    }
                }
            }

            /**
             * Initialize the DataTables plugin for the main table
             */
            dtApi = $('#table-points').DataTable( {
                data: pointsJson[0],
                renderer: "bootstrap",
                columns: columns,
                deferRender: true,
                //fixedHeader: true, // cannot use fixedHeader as it doesn't work with sideways scrolling
                //"scrollX": true, // not using scrollX as we do this manually via JavaScript translateX
                lengthMenu: [[10, 50, 100, 500, -1], [10, 50, 100, 500, "All"]],
                pageLength: 50, // Set the length to 50 for faster initial load time
                language: {
                    paginate: {
                        first: '<i class="bi-chevron-double-left"></i>',
                        last: '<i class="bi-chevron-double-right"></i>',
                        next: '<i class="bi-chevron-right"></i>',
                        previous: '<i class="bi-chevron-left"></i>'
                    },
                    url: pageLanguageUrl
                },
                /**
                 * When DataTables has initialized itself, we need to present the initial view for the user.
                 * For this, we need to make sure some things are prepared:
                 * - Search boxes for columns need to be rendered before hiding other than difficulty columns
                 * - Active difficulties are initialized to include all available difficulties
                 * After that, we change the display mode to trigger table values calculations etc.
                 */
                initComplete: function() {
                    if (loadId !== _dataLoadId) {
                        // The translation file of this table was still being fetched when a
                        // newer load replaced the table, so this view of the data is not the
                        // one to present. Becoming the table of the page is left to the
                        // callback of the load that superseded this one.
                        return;
                    }
                    dtVar = this.api();
                    addHeaderSearchInputs(); // need to be added when columns of all modes are still in DOM
                    for(diff in _difficulties) {
                        _activeDifficulties.push(diff);
                    }
                    // Make sure all hidden columns are hidden
                    dtVar.columns('.always-hidden').visible(false,false);
                    changeDisplayMode(dm.DIFFICULTY);
                    // Add note in our custom div in DataTables DOM template
                    $(".dt-note").html(_('You can use &lt; and &gt; in points columns search fields.'));
                },
                /**
                 * Calculate the Total column for all students in DataTables row callback
                 * based on all columns visible after the total column
                 */
                rowCallback: function( row, data, displayNum, displayIndex, dataIndex ) {
                    var api = this.api();
                    var visibleCols = api.columns().indexes('visible');
                    var sum = api.cells(dataIndex, api.columns()
                        .indexes()
                        .filter(function(value,index){return index > (TOTAL_COL_ID + 1) && (visibleCols[index] !== null)}))
                        .data()
                        .sum()
                    api.cell(dataIndex, TOTAL_COL_ID).data(sum);
                },
                /**
                 * On each table redraw, also recreate the summary rows
                 */
                drawCallback: function( settings ) {
                    if(_activeSummaryItems.length > 0) {
                        recreateSummaryRows(this.api());
                    }
                },
                /**
                 * Configure the DataTables-generated DOM (order of elements and Bootstrap classes)
                 * Note that we have a custom "dt-note" div that is used to display a note about
                 * using the < and > operators in number column search fields.
                 */
                dom: "<'row'<'col-md-3 col-sm-6'l><'col-md-6 col-sm-6'B><'col-md-3 col-sm-12'f>>" +
                        "<'row'<'col-sm-6'i><'col-sm-6 dt-note'>>" +
                        "<'row'<'#table-points-div.col-sm-12'tr>>" +
                        "<'row'<'col-sm-5'i><'col-sm-7'p>>",
                /**
                 * Data export buttons
                 */
                 buttons: [
                    $.extend( true, {}, {
                        exportOptions: {
                            columns: [ ':visible', '.sisu' ],
                            format: {
                                body: removeHtmlFromColumns
                            }
                        }}, {
                        text: '<i class="bi-file-earmark-arrow-down"></i> Sisu',
                        extend: 'csvHtml5'
                    } ),
                    $.extend( true, {}, buttonCommon, {
                        text: '<i class="bi-filetype-csv"></i> CSV',
                        extend: 'csvHtml5'
                    } ),
                    $.extend( true, {}, buttonCommon, {
                        text: '<i class="bi-clipboard"></i> ' + _('Copy to clipboard'),
                        extend: 'copyHtml5'
                    } ),
                    {
                        text: '<i class="bi-arrow-counterclockwise"></i> ' + _('Reset filters'),
                        action: function ( e, dt, node, config ) {
                            clearSearch();
                        }
                    }
                ]
            });

            /**
             * Custom search plugin for handling the range search for points columns.
             * Parsing of the search string to operator/value is offloaded to
             * parsePointsSearchVal function so it does not need to be done on each comparison
             *
             * The filters of DataTables belong to the page and not to a table, so loading
             * the data again would leave the filter of the previous table behind for good.
             * The filter is kept in a variable of its own so that the copy of the destroyed
             * table can be removed before the new one is added.
             */
            removeSearchFilter(_pointsRangeFilter);
            _pointsRangeFilter = function(settings, data) {
                for(var c in colSearchVals) {
                    var colVal = parseFloat(data[c]) || 0;
                    var operator = colSearchVals[c][0];
                    var searchVal = parseFloat(colSearchVals[c][1]) || 0;

                    if(operator === '>') {
                        if (colVal > searchVal) {
                            continue;
                        } else return false;
                    }
                    if(operator === '<') {
                        if (colVal < searchVal) {
                            continue;
                        } else return false;
                    }
                    if(colVal === searchVal) continue;
                    else return false;
                }
                return true; // if no objections, row should be included
            };
            $.fn.dataTable.ext.search.push(_pointsRangeFilter);

            // Initialize the bootstrap-multiselect plugin for module selection
            moduleSelectRef.multiselect({
                includeSelectAllOption: true,
                onDeselectAll: changeModuleSelection,
                onSelectAll: changeModuleSelection,
                onChange: changeModuleSelection,
                buttonText: buttonText,
                selectAllText: _("Select all"),
            });

            // Initialize the bootstrap-multiselect plugin for exercise selection
            exerciseSelectRef.multiselect({
                includeSelectAllOption: true,
                enableClickableOptGroups: true,
                onDeselectAll: changeExerciseSelection,
                onSelectAll: changeExerciseSelection,
                onChange: changeExerciseSelection,
                maxHeight: 500,
                buttonText: buttonText,
                selectAllText: _("Select all"),
            });

            // Save the jQuery DOM instance for later
            multiSelectSelector = $(".multiselect-container");

            /**
             * Event handlers for (de)selecting all summary rows at once
             */
            $('#summary-all').off('change.results').on('change.results', function() {
                if($(this).prop('checked')) {
                    summaryCheckboxesRef.prop('checked', true);
                    _activeSummaryItems = ["0","1","2","3","4","5","6"];
                } else {
                    summaryCheckboxesRef.prop('checked', false);
                    _activeSummaryItems = [];
                    recreateSummaryRows(dtVar);
                }
                // The summary values are calculated in recalculateTable, which also redraws the table
                recalculateTable();
            });

            /**
             * Event handlers for summary row selection checkboxes
             */
            $('.summary-checkbox').off('change.results').on('change.results', function() {
                _activeSummaryItems = [];
                summaryCheckboxesRef.each(function() {
                    if($(this).prop('checked')) _activeSummaryItems.push($(this).val());
                });
                /**
                 * If this was the last summary item checked, need to force summary rows
                 * removal as the DataTables draw callback is not called for some reason.
                 */
                if(_activeSummaryItems.length === 0) {
                    $('thead#table-heading').find('tr.summaryitem').remove();
                    $('#summary-all').prop('checked', false); // also uncheck the "All" box
                }
                // The summary values are calculated in recalculateTable, which also redraws the table
                recalculateTable();
            });

            /**
             * Show only students with submissions checkbox is handled by
             * dynamically creating/removing this DataTables search filter. The filter is
             * stored in _withSubmissionsFilter, because the filters of DataTables are shared
             * by all of its tables: the filter of a table that has been destroyed would
             * otherwise keep filtering the next table, too.
             */
            $('.withsubs-checkbox').off('change.results').on('change.results', function() {
                if($(this).prop('checked')) {
                    if (!tableIsAlive()) {
                        // The table is being reloaded, and the index of the column of the
                        // submission counts can only be looked up from a table that exists
                        return;
                    }
                    // The number of submissions of a student is in the hidden "Count"
                    // column. Its index is looked up from the column definitions
                    // instead of being hard-coded: other columns have been inserted
                    // before it in the past, which silently made this filter drop
                    // every student.
                    var subsCol = -1;
                    $.each(dtVar.settings()[0].aoColumns, function(i, col) {
                        if (col.mData === 'Count') {
                            subsCol = i;
                            return false;
                        }
                    });
                    // DataTables search filter, returns true if student has submissions
                    _withSubmissionsFilter = function( settings, searchData ) {
                        if (subsCol < 0) return true; // fail open if the column is missing
                        var subs = Number.parseInt(searchData[subsCol], 10) || 0;
                        return subs > 0;
                    };
                    $.fn.dataTable.ext.search.push(_withSubmissionsFilter);
                    // Make a dummy search with empty string so the newly added plugin is applied
                    dtVar.search('');
                    recalculateTableDebounced();
                } else {
                    // The filter is removed even if the table is gone: the filters of
                    // DataTables outlive a table, and leaving this one behind would keep
                    // the students without submissions hidden from the next table as well.
                    removeWithSubmissionsFilter();
                    if (tableIsAlive()) {
                        dtVar.search('');
                        recalculateTableDebounced();
                    }
                }
            });

            /**
             * Event listener and display logic for tag filters
             */
            $('.filter-users button').off('click.results').on('click.results', function(event) {
                event.preventDefault();
                let icon = $(this).find('i');
                if (icon.hasClass('bi-square')) {
                    icon.removeClass('bi-square').addClass('bi-check-square');
                } else {
                    icon.removeClass('bi-check-square').addClass('bi-square');
                }
                searchForSelectedTags();
            });
        })
        .fail(function(jqXHR, textStatus, errorThrown) {
            console.error("Loading student data failed.");
            console.error(errorThrown);
        });
    };

    // Event listener for AND/OR tag operator
    $('input.tags-operator').change(function(){
        searchForSelectedTags();
    });

    /**
     * To toggle whether only official points are displayed, we need to refetch the
     * data from backend. This is because the frontend logic is already very complex.
     */
    $('input.unconfirmed-checkbox').change(() => loadStudentData());
    $('input.unofficial-checkbox').change(() => loadStudentData());
    $('#ignore-last-mode-checkbox').change(() => loadStudentData());
    $(document).on("aplus:translation-ready", () => loadStudentData());

})(jQuery, document, window);

/* vim: set et ts=4 sw=4: */
