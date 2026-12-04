const editedExerciseForms = new Set();
const languageScrollKey = 'aplus:language-scroll';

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

  const anchor = position.anchor && document.getElementById(position.anchor);
  const maxScroll = document.documentElement.scrollHeight - window.innerHeight;
  const top = anchor
    ? window.scrollY + anchor.getBoundingClientRect().top - position.offset
    : maxScroll * position.fraction;
  window.scrollTo({top, behavior: 'instant'});
});
