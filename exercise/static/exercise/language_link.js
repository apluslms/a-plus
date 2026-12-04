(function ($) {
  const set_language_url = (document.currentScript ?
    $(document.currentScript) :
    $('script').last()) // Ugly solution for IE11
    .attr('data-set-lang');

  $(document).on('click', 'a.change-language[data-target-lang]', function () {
    const target = new URL(this.getAttribute('href') === '#' ? window.location.href : this.href);
    if (target.origin === window.location.origin) target.searchParams.delete('hl');
    if (!prepareLanguageSwitch(target)) return false;

    $.post(set_language_url, { language: this.dataset.targetLang }).done(function () {
      if (target.href === window.location.href) window.location.reload();
      else window.location.href = target.href;
    });
    return false;
  });
})(jQuery);
