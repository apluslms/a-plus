$(function () {
  $.fn.addStickyButton = function (localStorageKey) {
    // The "sticky" feature is enabled if ResizeObserver is available and there
    // are submitted files (= there are two columns)
    const canSticky = $('.submitted-file').length > 0 && typeof window.ResizeObserver === 'function';
    if (!canSticky) {
      return [];
    }

    let isSticky = localStorage.getItem(localStorageKey) === 'true';
    if (isSticky) {
      this.addClass('sticky');
    }

    const stickyButton = {
      action: () => {
        isSticky = localStorage.getItem(localStorageKey) === 'true';
        localStorage.setItem(localStorageKey, !isSticky);

        const toggleSticky = function (parent, iconSelector) {
          const tabPanes = parent.children('.tab-pane');
          tabPanes.each(function () {
            const element = $(this);
            element.toggleClass('sticky');

            // 'Scroll separately' buttons for other tabs will be out of sync unless we manually sync their state
            if (!element.hasClass('active')) {
              element
                .find(iconSelector)
                .toggleClass('bi-square')
                .toggleClass('bi-check-square');
            }
          });
        };

        // Synchronize the 'Scroll separately' buttons
        let iconSelector;
        if (localStorageKey === 'submissionSticky') {
          iconSelector = `.submitted-file-data > div > p > button:contains(${_("Scroll separately")}) > i`;
        } else {
          iconSelector = `div > p > button:contains(${_("Scroll separately")}) > i`;
        }
        toggleSticky(this.parent(), iconSelector);
      },
      icon: isSticky ? 'check-square' : 'square',
      text: _('Scroll separately'),
      toggle: true,
    };

    // When the assessment bar changes size (the textarea can be resized by
    // the user), change the --sticky-top variable to adjust the stickied
    // element's size and position. See also: _assessment.scss
    const panelHeading = $('.assessment-panel .card-header');
    const observer = new ResizeObserver(() => {
      $(this).parent().css('--sticky-top', panelHeading.outerHeight() + 'px');
    });
    observer.observe(panelHeading.get(0));

    return [stickyButton];
  }

  $(document).on('aplus:translation-ready', function() {
    const currentPath = window.location.pathname;
    $("a.deviations-link").attr("href", function(i, href) {
      return `${href}&previous=${currentPath}`;
    });

    // Validate the manual grading points field against the exercise's maximum
    // points before submitting. The limits and the error message are provided
    // by the form as data attributes (see SubmissionReviewForm in
    // exercise/forms.py). The server validates the same limit in form.clean().
    $('.assessment-panel input[name="points"]').each(function () {
      const pointsInput = $(this).on('input change', function () {
        const input = this;
        const minPoints = parseInt(input.min, 10) || 0;
        const maxPoints = parseInt(input.dataset.maxPoints, 10);
        const value = parseInt(input.value, 10);
        input.setCustomValidity('');
        let isOutOfRange = false;
        if (input.value !== '' && !isNaN(value)) {
          if (!isNaN(maxPoints) && value > maxPoints && value !== Number(input.dataset.extraCreditPoints)) {
            // Show the translated server error instead of the native message
            input.setCustomValidity(input.dataset.maxPointsError || '');
            isOutOfRange = true;
          } else if (value < minPoints) {
            // Below the minimum: the native validation message is kept
            isOutOfRange = true;
          }
        }
        $(input).toggleClass('is-invalid', isOutOfRange);
      });
      // Block submitting while the field is invalid (the native validation
      // message shows the translated error from the data attribute) and mark
      // the field visibly on a prevented submit attempt.
      pointsInput.closest('form').on('submit', function (event) {
        const input = pointsInput.get(0);
        if (input && !input.checkValidity()) {
          event.preventDefault();
          event.stopPropagation();
          input.reportValidity();
          $(input).addClass('is-invalid');
        }
      });
      // Validate the initial value in case the form re-renders with errors
      pointsInput.trigger('input');
    });

    // Activate the first tab
    $('.grader-container-tabs').find('li a').first().tab('show');

    // Create links for switching between assistant feedback and grader
    // feedback in the assessment bar
    const feedback1 = $('#id_assistant_feedback').parent();
    const feedback2 = $('#id_feedback').parent();
    feedback1.addClass('feedback-toggle');
    feedback2.addClass('feedback-toggle d-none');
    const label1 = feedback1.find('label');
    const label2 = feedback2.find('label');
    const feedbackToggleButton = $('<button class="aplus-button--secondary aplus-button--xs"></button>')
      .attr({
        'data-bs-toggle': 'visibility',
        'data-bs-target': '.feedback-toggle'
      });
    label1.after(feedbackToggleButton.clone().text(label2.text())).after(' | ');
    label2.before(feedbackToggleButton.clone().text(label1.text())).before(' | ');

    // Load the submitted files
    const loadedFiles = new Set();
    $('.submitted-file').each(function () {
      const element = $(this);
      const fileId = element.data('id');
      const fileViewable = element.data('viewable');
      let fileUrl = element.data('url');
      if (fileUrl && fileViewable && !loadedFiles.has(fileId)) {
        loadedFiles.add(fileId);

        const loadFileContent = (url) => {
          element.find('.submitted-file-progress').removeClass('d-none');
          element.find('.submitted-file-error').addClass('d-none');

          $.get(url, function (data) {
            const text = $('<pre/>').text(data);
            text.attr('data-url', url);
            text.attr('data-filename', element.data('filename'));
            element.find('.submitted-file-data').html(text);
            const extraButtons = element.addStickyButton('submissionSticky');

            // Add ignore whitespace toggle button if comparing files
            if (url.includes('compare_to=')) {
              const urlObj = new URL(url, window.location.origin);
              const isIgnoringWhitespace = urlObj.searchParams.get('ignore_trailing_whitespace') === 'yes';

              const whitespaceButton = {
                action: () => {
                  // Toggle the parameter in the current file URL
                  const newFileUrl = new URL(url, window.location.origin);
                  const currentIgnoring = newFileUrl.searchParams.get('ignore_trailing_whitespace') === 'yes';

                  if (currentIgnoring) {
                    newFileUrl.searchParams.delete('ignore_trailing_whitespace');
                  } else {
                    newFileUrl.searchParams.set('ignore_trailing_whitespace', 'yes');
                  }

                  // Update the stored URL and reload this specific file
                  fileUrl = newFileUrl.toString();
                  element.data('url', fileUrl);
                  loadFileContent(fileUrl);
                },
                icon: isIgnoringWhitespace ? 'check-square' : 'square',
                text: _('Ignore trailing whitespace'),
                toggle: true,
              };

              extraButtons.push(whitespaceButton);
            }

            text.highlightCode({extraButtons, compareMode: url.includes('compare_to=')});
          })
          .fail(function () {
            element.find('.submitted-file-error').removeClass('d-none');
          })
          .always(function () {
            element.find('.submitted-file-progress').addClass('d-none');
          });
        };

        loadFileContent(fileUrl);
      }
    });

    const containerElement = $('.grader-container');
    containerElement.find('.grader-tab').each(function () {
      const tabElement = $(this);
      // Check if the tab contains a 'pre' element to attach buttons to
      const preElement = tabElement.children('pre');

      // Add a sticky button only for the grader feedback tab
      const tabId = tabElement.attr('id');
      const extraButtons = tabId === 'grader-feedback' ? tabElement.addStickyButton('graderFeedbackSticky') : [];

      if (preElement.length === 1) {
        // "Highlight" the grader feedback to get line numbers and buttons
        preElement
          .addClass('hljs language-plaintext')
          .highlightCode({
            extraButtons: extraButtons,
            noDownload: true,
          });
      } else {
        tabElement.children().wrapAll('<div class="grader-html-output"></div>');
        $('.grader-html-output').highlightCode({
          extraButtons: extraButtons,
          noHighlight: true,
          noWrap: true,
          noDownload: true,
          noCopy: true,
        });
      }
    });
  });
});
