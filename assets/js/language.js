const editedExerciseForms = new Set();
const languageScrollKey = 'aplus:language-scroll';

function showCourseLanguageNotice() {
  const template = document.getElementById('course-language-notice');
  if (!template || !window.bootstrap?.Popover) return;

  const key = `courseLanguageNoticeDismissed:${template.dataset.courseInstance}`;
  const isDismissed = () => {
    try {
      return localStorage.getItem(key) === 'true';
    } catch {
      return false;
    }
  };
  if (isDismissed()) return;

  const toggle = document.getElementById('language-menu-toggle');
  const menu = toggle.parentElement;
  const content = template.content.firstElementChild.cloneNode(true);
  const popover = new bootstrap.Popover(menu, {
    animation: false,
    container: menu,
    content,
    customClass: 'course-language-notice',
    html: true,
    placement: 'bottom',
    template: '<div class="popover" role="group"><div class="popover-arrow"></div><div class="popover-body"></div></div>',
    trigger: 'manual',
  });
  const listeners = new AbortController();
  const listenerOptions = {signal: listeners.signal};
  const removeNotice = () => {
    listeners.abort();
    popover.hide();
    popover.dispose();
  };
  toggle.addEventListener('show.bs.dropdown', () => popover.hide(), listenerOptions);
  toggle.addEventListener('hidden.bs.dropdown', () => popover.show(), listenerOptions);
  window.addEventListener('pageshow', event => {
    if (event.persisted && isDismissed()) removeNotice();
  }, listenerOptions);
  content.querySelector('button').addEventListener('click', () => {
    removeNotice();
    toggle.focus();
    try {
      localStorage.setItem(key, 'true');
    } catch {
      return;
    }
  });
  popover.show();
}

showCourseLanguageNotice();

function markEditedExercise(event) {
  const form = event.target.closest('#exercise-page-content form, [data-aplus-exercise] form');
  if (form) editedExerciseForms.add(form);
}

function prepareLanguageSwitch(target) {
  if ([...editedExerciseForms].some(form => form.isConnected) &&
      !window.confirm(document.body.dataset.languageSwitchConfirm)) {
    return false;
  }
  if (target.origin !== window.location.origin) return true;

  const anchor = document.elementFromPoint(window.innerWidth / 2, 100)?.closest('[id]');
  const maxScroll = document.documentElement.scrollHeight - window.innerHeight;
  try {
    sessionStorage.setItem(languageScrollKey, JSON.stringify({
      path: target.pathname,
      anchor: anchor?.id,
      offset: anchor?.getBoundingClientRect().top,
      fraction: maxScroll > 0 ? window.scrollY / maxScroll : 0,
    }));
  } catch {
    return true;
  }
  return true;
}

document.addEventListener('input', markEditedExercise);
document.addEventListener('change', markEditedExercise);
document.addEventListener('reset', event => editedExerciseForms.delete(event.target));

document.addEventListener('submit', event => {
  if (!event.target.matches('form[data-language-switch]')) return;
  const next = event.target.elements.namedItem('next');
  const target = new URL(next.value, window.location.href);
  target.hash = window.location.hash;
  if (prepareLanguageSwitch(target)) {
    next.value = target.pathname + target.search + target.hash;
  } else {
    event.preventDefault();
  }
});

document.addEventListener('click', event => {
  const link = event.target.closest('a[data-language-switch]');
  if (!link || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  const target = new URL(link.href);
  target.hash = window.location.hash;
  if (prepareLanguageSwitch(target)) {
    link.href = target.href;
  } else {
    event.preventDefault();
  }
});

window.addEventListener('load', () => {
  let position;
  try {
    position = JSON.parse(sessionStorage.getItem(languageScrollKey));
    sessionStorage.removeItem(languageScrollKey);
  } catch {
    return;
  }
  if (!position || position.path !== window.location.pathname) return;

  const chapter = document.getElementById('exercise-page-content');
  if (chapter) chapter.dataset.restoreLanguageScroll = 'true';
  const restore = () => {
    const anchor = position.anchor && document.getElementById(position.anchor);
    const maxScroll = document.documentElement.scrollHeight - window.innerHeight;
    const top = anchor
      ? window.scrollY + anchor.getBoundingClientRect().top - position.offset
      : maxScroll * position.fraction;
    window.scrollTo({top, behavior: 'instant'});
  };
  if (chapter?.querySelector('[data-aplus-exercise]') && !chapter.dataset.chapterExercisesLoaded) {
    chapter.addEventListener('aplus:chapter-exercises-loaded', restore, {once: true});
  } else {
    restore();
  }
});
