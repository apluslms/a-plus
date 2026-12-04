from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('news', '0005_news_language'),
    ]

    operations = [
        migrations.AlterField(
            model_name='news',
            name='language',
            field=models.CharField(default='-', max_length=30, verbose_name='LANGUAGE'),
        ),
    ]
