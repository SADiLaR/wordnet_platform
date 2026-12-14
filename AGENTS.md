# AGENTS.md

Guidance for coding agents and contributors working on this repository.
It serves two purposes: writing code that fits the project, and reviewing a change before it goes into a pull request.
For setup, see `README.md`; for the Playwright tests, see `TESTING.md`.

## Project

A Django + HTMX platform for developing and maintaining wordnets, built for the African Wordnet Project at SADiLaR.
The Django project lives in `app/`. The key apps are:

- `lex`: the wordnet data models and the admin interface.
- `editor`: the interface that wordnet developers work in, and the data model for managing assigned work.

The wordnet data comes from an older tool, and its quality varies.
Code that reads it handles missing and inconsistent values rather than assuming they've been cleaned up.

## Running things

The development environment runs in Docker Compose (`docker compose up`).
With it running:

```
docker compose exec web python manage.py test           # run all tests
docker compose exec web python manage.py test editor    # run one app's tests
docker compose exec web python manage.py migrate        # run migrations
docker compose exec web ruff format .                   # format
docker compose exec web ruff check .                    # lint
```

Without Docker, the same commands run from `app/` as `python manage.py …` and `ruff …`, in a virtual environment with `requirements.txt` installed and the variables from `.env` exported.
This is how CI runs them.

### Before opening a pull request

CI runs these, and a pull request must pass them:

- `python manage.py check`
- `python manage.py makemigrations --check --no-input`: no model change is missing its migration.
- `python manage.py test`: all apps, not only the one that changed.
- `ruff format --diff .` and `ruff check --diff .`
- No commit on the branch is a `fixup!`, `squash!`, `edit!` or `drop!` commit.

## How the editor works

The wordnets are developed from Princeton WordNet, the source wordnet, which the `SOURCE_WORDNET_ID` setting identifies.
Its synsets are shown in the editor, but can't be edited there.

Most editing happens on the synset page, whose views are in `editor/views.py`.
The page's context comes from `_synset_card_context()`, which also runs the quality checks for synsets that can be edited.
That makes it the slow part of loading the page, so a view that updates only one part of the page builds a context with just what that part needs.

A change to a synset's data puts the synset back into draft status.
Views save the synset with `_save_updated_synset()`, which does that.

## Writing code

- Code, comments, docstrings, templates and tests don't refer to files outside this repository: reviewers can't see them.
  State what's needed in place instead.
- They don't refer to pull request numbers or the names of planned work: those only mean something while the work is being planned.
  Say what the code does, or will do.
- Comments and docstrings don't describe what's in the database (e.g. "all existing words are already NFC"): data changes, and a reader can't tell which database or when.
  Describe what the code does and why; findings about the data go in the pull request description.

## Pull requests

- A feature is planned as a series of small pull requests.
  When one is getting big, that is worth raising before it grows further.
- The description explains the key decisions in non-trivial code, so that reviewers know what to look at.
- Changes made for review feedback go in fixup commits (`git commit --fixup=<commit>`), so reviewers can see what changed since they last looked.
  Once the pull request is approved, they're squashed into their commits with `git rebase -i --autosquash`.
  CI fails while fixup commits remain on the branch.

## Conventions

### Python

- Docstrings start with a single short summary line, which IDEs show on its own (PEP 257).
  Anything more goes after a blank line, with the closing `"""` on a line of its own.
- Use `select_related` to avoid N+1 queries; annotate query counts in tests with `assertNumQueries`.
- Querysets shown to users get an explicit `order_by` that means something to them (e.g. alphabetical); use `pk` only to break ties.
- When two views would share their steps (load, validate, save, render), write one view and branch only where they differ, e.g. an optional pk where add builds `Model(parent=…)` and edit loads the object.
- Keep the number of queries a view in the editor app makes low.
  Where a model change would reduce it, suggest it.
- Validate at the view boundary; rely on model constraints (`PROTECT`, `UniqueConstraint`) for enforcement.
- Validate user input with a Django `Form` where there is one, so errors come as lists per field (`form.errors`) and the template can show each next to its input.
  A helper that returns one error string is fine only when there's no input field and one thing to report.
- Translation strings use `%(word)s` style, not f-strings, inside `_()`.

### Templates

- Always consider accessibility: add `aria-label` to icon-only controls, use `aria-hidden` on decorative elements, and use semantic input types.
- Keep symbols that aren't words (e.g. `+`, `×`, `→`) outside `{% trans %}` and `{% blocktrans %}`, so translators only see words and can't drop or move them.
- Hide decorative symbols beside text from screen readers with `<span aria-hidden="true">`.
  Not needed when the control has an `aria-label`, which already replaces its visible text.
- `{% include %}` must be on a single line: multi-line syntax renders as literal text.
- Put one HTML attribute per line, so that a diff shows only the attributes that changed.
- Keep template lines to about 100 characters where possible.
  To shorten a line: put nested elements on their own lines, put attributes one per line, and wrap long translatable text in `{% blocktrans trimmed %}`.
  Where the template language forces a long line (`{% include %}` and `{# … #}` must each stay on one line), shorten it by assigning values first (`{% trans "…" as label %}`, `{% url … as url %}`) and passing the variables in; use `{% comment %}` for comments that need more than one line.
- Wrap the containers of hover-reveal delete buttons in the `hover-reveal-delete` class (the CSS handles the rest).
- When writing a form field's HTML by hand, take `name`, `maxlength` and the value from the bound field (`form.x.html_name`, `form.x.field.max_length`, `form.x.value`) rather than hard-coding them, so the template and form can't drift apart.
- Use typographic quotes (“ ”) in interface text.
  Quote wordnet content with `<q>`, so the quotes come from CSS and aren't copied with the text.
  Where the content is what the user typed (e.g. a search term), the typing wins: show it in `<strong>`, as search results highlight it, not in `<q>`.
- When a delete also removes related data (`CASCADE`), the confirmation names it and appears after that content; users shouldn't need to know the data model.

### CSS

- Consider Bootstrap first: before writing a custom class, check whether Bootstrap's utility classes (`border-*`, `bg-*-subtle`, `text-*`, spacing) already do the job, and use them in the template instead.
  Write a custom class only when no combination of utilities fits, and say in the pull request which Bootstrap option was considered and why it was rejected.
- When using a utility for a theme colour the project overrides (e.g. `primary`), check that its derived variables (`--bs-primary-bg-subtle`, `--bs-primary-border-subtle`, …) are overridden too; otherwise they fall back to Bootstrap's defaults.
- No vertical alignment of property values.
- A single space after the colon, always.
- Use CSS custom properties (`var(--token)`) rather than raw values.
- Dark mode: define tokens on `:root`, and redefine them under `@media (prefers-color-scheme: dark)` and `:root[data-theme="dark"]`.

### Documentation

- In Markdown files, put each sentence on a line of its own, so that a diff shows only the sentences that changed.
  Markdown joins the lines of a paragraph, so the rendered text is unchanged.
  In a list item, indent the continuation lines to the item's text.
  Table rows must stay on one line.
- Describe what happens and who does it, not instructions to the reader: “The project lead opens **Synsets** in the admin”, not “Open **Synsets**”.

### Tests

- Each app's tests live in its `tests.py`.
- Use `self.assertNumQueries(n)` as a context manager around every view call, and annotate each query in a comment block above it.
- Query counts check performance, not behaviour.
  When a test checks what a view did (saved or didn't save, looked something up or didn't), assert it directly: on the database, the history, the context or the response.
  Then a reader can see why the test passes.
  Rely on the count alone only where the difference is purely in queries (e.g. a lazy load), and say so in a comment.
- Test the security-relevant case (wrong owner, mismatched foreign key) for every view that changes data.
- Don't write tests that only check framework behaviour (e.g. `@require_POST` returning 405); test the project's own logic.
- Before the view call, assert the initial state that the test's final assertions depend on, so a test can't pass without the view doing its job.
  Put these assertions outside the `assertNumQueries` block, and call `refresh_from_db()` after a queryset `.update()` before checking an object.
- Compare a queryset with `self.assertQuerySetEqual(qs, [...])` (with `transform=` to compare e.g. texts, `ordered=False` if order doesn't matter), not `assertEqual(list(qs), [...])`; for other sequences use `assertSequenceEqual` or `assertCountEqual`.
- `EditorViewTest.setUp` creates a shared fixture.
  Add to it sparingly; prefer local setup in the test method.
- Test behaviour (what's offered, refused, saved, said), not layout: find controls by their text or `aria-label`, and compare a message's text (`strip_tags`), not CSS classes or markup structure.
  The layout will keep changing.
- Before new or changed tests go up for review, check them for redundancy: each behaviour is tested once, in the test closest to it; a check that another test already makes (e.g. the redirect, for every refusal) isn't repeated; a test that sends the same request as another adds its assertions there instead.
  Then break the code briefly, to confirm that each remaining test catches what it is for, and restore it.
  The pull request description says what was merged or removed, and why the rest stays.

### Known Django template gotchas

- The `add` filter fails on `str + int`: split the value into two template variables.
- A `defaultdict` passed to the context must be converted to a plain `dict` first: the template engine triggers the default factory when it looks up `items`.

## Reviewing a change

A review before a pull request compares the branch with `master` (`git diff master...HEAD`) and checks:

- Correctness: the change does what its commits say, including on missing or inconsistent data.
- Security: every view that changes data refuses another user's or another synset's objects, and has a test for that.
- Queries: no N+1 queries, and every annotated query list matches what the view actually runs, lazy loads included.
- Tests: the behaviour that changed is tested, following the conventions above, and no test is redundant.
- Migrations: every model change has one.
- Translation and accessibility: interface text is translatable, and controls are labelled.
- The conventions above.

Each finding names the file and line, says what is wrong and why, and suggests a fix.
Bugs are listed first, separately from convention issues.
