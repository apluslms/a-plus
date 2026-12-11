from django import forms
from django.conf import settings
from django.utils.translation import get_language_info
from django.utils.translation import gettext_lazy as _

from .models import News


class NewsForm(forms.ModelForm):

    language = forms.ChoiceField(label=_('LANGUAGE'))
    email_students = forms.BooleanField(
        required=False,
        label=_("SEND_EMAIL_TO_STUDENTS"),
    )
    email_staff = forms.BooleanField(
        required=False,
        label=_("SEND_EMAIL_TO_STAFF"),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        course_languages = self.instance.course_instance.languages if self.instance.course_instance_id else []
        languages = course_languages or [code for code, _ in settings.LANGUAGES]
        if self.instance.pk and self.instance.language not in ['-', *languages]:
            languages = [*languages, self.instance.language]
        choices = [('-', _('ALL_LANGUAGES'))]
        for code in languages:
            try:
                label = get_language_info(code.lower())['name_local']
            except KeyError:
                label = code
            choices.append((code, label))
        self.fields['language'].choices = choices

    class Meta:
        model = News
        fields = [
            'audience',
            'publish',
            'pin',
            'email_students',
            'email_staff',
            'language',
            'title',
            'body',
        ]
