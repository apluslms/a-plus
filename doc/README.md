Installing Local Development and Test Environment for A+
========================================================

## Prerequisites

A+ uses containers to support local development and to power the CI/CD pipeline.
Therefore you need to have the following installed:
- [Docker Engine](https://docs.docker.com/engine/install/)
- [Docker Compose](https://docs.docker.com/compose/install/)

Note that you will need to have admin rights to install these correctly.

Alternatively, you can have comparable software which enable you to use the commands `docker` and `docker-compose`.

If you are going to use Django translations, you must install the GNU **gettext** utilities
- [gettext Ubuntu](https://packages.ubuntu.com/search?keywords=gettext).
- [gettext Windows](https://mlocati.github.io/articles/gettext-iconv-windows.html)

## Running A+ in a container

1. Follow the installation steps of [course-templates](https://github.com/apluslms/course-templates#installation) to get a template course running.

2. After the installation, you should have A+ running at http://localhost:8000.

3. There are four main user-roles in A+.
These all have readymade accounts, which can be used during development:

   ```
   username: root, password: root (Using A+ as a superuser)
   username: teacher, password: teacher (Using A+ as a teacher)
   username: student, password: student (Using A+ as a student)
   username: assistant, password: assistant (Using A+ as a course assistant)
   ```

4. You can manage the database, user accounts and the content of the presented template course at http://localhost:8000/admin.
You can log in with the superuser-account:

   ```
   username: root, password: root
   ```

5. You can stop the containers with `CTRL + C`.

## Developing the code of A+ (this repository) ###

In order to develop the code within A+, you will need to have this repository, and the aforementioned [course-templates](https://github.com/apluslms/course-templates#installation) forked and/or cloned on your machine.
They can be located in separate directories.

1. Fork this repository by clicking "Fork"-button at the top of the page.

2. Clone the forked repository to your machine with e.g.:

   ```sh
   $ git clone git@github.com:your-github-username/a-plus.git a-plus
   ```

3. To see the changes you make into the code, you need to mount the A+ code in the `docker-compose.yml` file.
The file can be found at the root of the `course-templates` project.
Mounting happens by adding the path to your cloned a-plus directory to the `volumes`-section of the `docker-compose.yml`:

   ```yaml
   # ...
   services:
     # ...
     plus:
       image: apluslms/run-aplus-front
       volumes:
       - data:/data
       # mount development version to /srv/aplus, when write access is not required
       - /home/user/a-plus/:/srv/aplus/:ro
       # or to /src/aplus, when write access is required
       #- /home/user/a-plus/:/src/aplus/:ro
       ports:
         - "8000:8000"
       depends_on:
         - grader
   # ...
   ```
If you wish to use features which require write access, e.g. update translations, change the `/srv/` to `/src/`.
Using `/srv/` will allow the Django process to reload the code without stopping the container, but features which require the write access are not possible.

4. Download and build all required support files by running the following script in the a-plus project root:

   ```sh
   $ cd [A-PLUS PROJECT ROOT]
   $ ./compile_sass.sh
   ```

5. Run the code within the container:

   ```sh
   $ cd [COURSE-TEMPLATES PROJECT ROOT]
   $ ./docker-up.sh
   ```

**Note that if you wish to develop the code in other services related to A+ (e.g. [mooc-grader](https://github.com/apluslms/mooc-grader), which handles grading of some exercises), you need to follow the instructions given for those services, for example:**

- [Instructions for running the mooc-grader code](https://github.com/apluslms/run-mooc-grader)
- [Instructions for ACOS server](https://github.com/apluslms/run-acos-server)

## Making changes to Sass or JavaScript files

1. Ensure you followed the steps above and have the a-plus code mounted within the `docker-compose.yml` file and the containers running with `./docker-up.sh`.
2. In order to see changes in styles when working on the SCSS files, open up another terminal and run the following commands in the a-plus project root:

    ```sh
   $ cd [A-PLUS PROJECT ROOT]
   $ ./compile_sass.sh
   ```

   After the `compile_sass.sh` script finishes its execution, you can start monitoring the changes of the sass compiler by executing the following command.

   ```sh
   $ cd [A-PLUS PROJECT ROOT]
   $ ./dev_assets_watch_sass.sh
   ```

The command will start a container, which will monitor Sass directories for changes and compile them to CSS files when changes are detected.
Note that if you have mounted the code to `/src/`, you need to restart the servers for these updates to take effect.

3. After completing the changes and before committing them, run:

   ```sh
   $ ./compile_sass.sh
   ```

4. Include the built production versions of JavaScript and CSS files (e.g. `css/main.css` and `css/main.css.map`) into the git commit with your changes.

## Making changes to the asset packages

The `assets_src/` contains folders, which are npm packages and should install compiled files to `assets/` as part of `npm install`.
To manage these, you can use `./dev_assets_run_npm.sh`, which runs npm commands in a container.
For example, to update `package.json` of the `translate-js`, run `./dev_assets_run_npm.sh translate-js update`.

## Running tests and updating translations

Some parts are still easier to do without containers, tests and translations are such.
Therefore they are run and updated outside the containers, within a virtual environment.

### Prerequisities

- python3 installed
- [Python module venv (or virtualenv)](https://packaging.python.org/guides/installing-using-pip-and-virtual-environments/#installing-virtualenv) installed
- For translations: gettext (`aptdcon --install gettext` or `sudo apt-get install gettext`)

1. Create a virtual environment for a-plus and activate it:

   ```sh
   $ python3 -m venv venv_aplus
   $ source venv_aplus/bin/activate
   ```

2. Install necessary requirements for development:

   ```sh
   $ cd [A-PLUS PROJECT ROOT]
   $ pip3 install --upgrade pip setuptools wheel
   $ pip3 install -r requirements.txt
   ```

3. Create a `local_settings.py` -file at `a-plus/local_settings.py`.
There is an example file `local_settings.example.py`, which you can use as a starting point.

4. Ensure your `local_settings.py` contains at least the following lines:

   ```
   DEBUG = True
   BASE_URL = 'http://localhost:8000/'
   ```

5. Run the existing django migrations:

   ```sh
   $ python3 manage.py migrate
   ```

6. You can now run the local version without a container:

   ```sh
   $ python3 manage.py runserver
   ```

If you need to be able to login or use the admin-page while running the code without a container, you can create a superuser by following [these instructions](https://docs.djangoproject.com/en/3.0/intro/tutorial02/#introducing-the-django-admin).

### Unit tests

1. Run the unit tests:

   ```sh
   $ python3 manage.py test
   ```

### Updating translations for Finnish and English versions

Before creating a pull request, you need to ensure that the [English strings](https://github.com/apluslms/a-plus/blob/master/locale/en/LC_MESSAGES/django.po) and [Finnish translations](https://github.com/apluslms/a-plus/blob/master/locale/fi/LC_MESSAGES/django.po) are up-to-date.
Translations are handled with [Django](https://docs.djangoproject.com/en/2.2/ref/django-admin/#django-admin-makemessages) and are done outside the container.
If you have added new strings with new string keys, make sure that the keys are in [the correct format](https://apluslms.github.io/contribute/styleguides/gettext/#msgid-format).

1. In order to update the files containing translations, run:

   ```sh
   $ python3 manage.py makemessages --no-obsolete --add-location file --all
   ```

2. You can easily check the lines that were affected:

   ```sh
   $ git diff locale/fi/LC_MESSAGES/django.po
   $ git diff locale/en/LC_MESSAGES/django.po
   ```

3. Add new English texts and Finnish translations for the lines you have created.
   If you wish to edit existing strings, alter the corresponding `msgstr` strings in the English and/or Finnish files.

4. And compile the translations to ensure they are working:

   ```sh
   $ python3 manage.py compilemessages
   ```

The final step can also be used to ensure that the translations work, when the code is run in a container and mounted to `/srv/`.

### Updating JavaScript translations

For new interface text, prefer translating it in the Django template and passing
it to JavaScript in a `data-*` attribute or via `json_script`. This uses the same
catalog as the rest of the interface.

For code that uses the [JavaScript translation helper](../assets_src/translate-js/README.md):

1. Use `_('English source text')` in JavaScript. Keep the same source text as the
   key in the relevant JSON file in [assets/js-translations](../assets/js-translations).
   Keep any `%{name}` placeholders in the translated value.
2. Put shared strings in `utils.fi.json` and page-specific strings in the file
   for that feature. The base template loads shared strings and only includes
   `teacher.fi.json` for teachers. Other features include their files in the
   `js-translations` block using `data-translation` and the matching `hreflang`.
   Keep these catalogs separate so pages do not load translations they don't use.
3. Check the page in English and Finnish. Usage that depends on the loaded
   catalog should wait for `aplus:translation-ready`. JSON edits do not require
   rebuilding the JavaScript helper. Re-run `collectstatic` when serving
   collected assets rather than through `runserver`.

### Adding an interface language

The **A+ interface** setting is independent of the **Course content** setting.
The interface uses the saved account preference, or a language cookie and
browser preference when none is saved. Course content uses the course choice,
or the interface language when that language is offered by the course. If it
isn't offered, the course uses its first language. A course URL with `?hl=fi`
previews Finnish content if offered without changing either preference.

To offer another interface language, add its Django language code to
`LANGUAGES` in `local_settings.py`, supply and compile its Django catalog, and
provide the matching JavaScript translations. For example, Simplified Chinese
uses `zh-hans` in `LANGUAGES` and `locale/zh_Hans/LC_MESSAGES/django.po`.
Initialize the catalog with `python3 manage.py makemessages -l zh_Hans`, then
translate the entries before running `python3 manage.py compilemessages`.
Set `LANGUAGE_CODE` to that code only when the catalog is ready to be the site
default. A+ does not ship a Simplified Chinese catalog; adding the code alone
does not translate the interface or course material.

## Enabling/disabling JWT permission checks

JWT permission checks are disabled when aplus-auth's `DISABLE_LOGIN_CHECKS`
setting is true. This should be the case automatically when `DEBUG` is true,
unless you have overridden the default aplus-auth library settings.

When JWT permission checks are enabled, you'll need to configure the auth
settings. See [DEPLOYMENT](DEPLOYMENT.md) for more information.
(RSA keys, `APLUS_AUTH`, `ALIAS_TO_PUBLIC_KEY` and `URL_TO_ALIAS`)

For more information, see the [aplus-auth](https://github.com/apluslms/aplus-auth)
settings.

## Model inheritance

All models in A+ that use [multi-table inheritance](https://docs.djangoproject.com/en/4.0/topics/db/models/#multi-table-inheritance)
inherit from the `ModelWithInheritance` model. This model's default manager is
`ModelWithInheritanceManager`, which inherits from `InheritanceManager`
provided by the [django-model-utils](https://django-model-utils.readthedocs.io/en/latest/)
library.

When constructing querysets using the `InheritanceManager.select_subclasses`
method, the queryset will always return objects as their actual subclasses,
a.k.a. their "leaf classes". For example, when querying for `LearningObject`s,
the resulting objects will be of type `CourseChapter`, `BaseExercise`,
`LTIExercise`, or whatever their actual subclasses are. Using standard Django
querysets (without `InheritanceManager`), the resulting objects will all be of
type `LearningObject`.

`select_subclasses` is called in `ModelWithInheritanceManager.get_queryset`,
ensuring that objects are _almost_ always returned as their actual subclasses
without needing to call `select_subclasses` in queries. There are two
exceptions to this rule:

1. Accessing a **single related object**, via `OneToOneField` or `ForeignKey`
   (e.g. `Submission.exercise`), uses the related model's **base manager**
   (which is usually Django's `Manager` class) instead of its
   **default manager** (which is accessed via `objects`).

   To work around this limitation, there are two custom relationship field
   classes, `DefaultOneToOneField` and `DefaultForeignKey`, which use the
   default manager, and thus ensure that the related object is always returned
   as its actual subclass. These custom field classes are currently used in
   all relationships that reference an inherited model.

   Discussion about this issue: https://github.com/jazzband/django-model-utils/issues/11

2. `select_related` will not fetch the related objects as their actual
   subclasses. In the following snippet, the `exercise` variable will not be an
   instance of its actual subclass, which could be e.g. `LTIExercise`.

   ```python
   submissions = Submission.objects.select_related('exercise')
   for submission in submissions:
       exercise = submission.exercise
   ```

   If you want to ensure the `exercise` is an instance of its actual subclass,
   omit the `select_related` call, or use `prefetch_related` instead, or call
   the `as_leaf_class` method on the `exercise`.
