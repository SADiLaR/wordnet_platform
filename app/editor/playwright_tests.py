import pytest
from django.template.loader import render_to_string
from django.urls import reverse
from playwright.sync_api import Page, expect

from lex.models import Language, PartOfSpeech, Sense, Synset, Word, Wordnet

# This file is called playwright_tests.py to avoid manage.py test (test*.py)
# picking it up and executing it.

VIEWPORTS = {
    "mobile": {"width": 360, "height": 800},
    "small_screen": {"width": 1024, "height": 768},
    "desktop": {"width": 1280, "height": 720},
}


def test_front_page_title(page: Page):
    page.goto("/")

    expect(page).to_have_title("AfWN Editor")


@pytest.mark.usefixtures("logged_in")
def test_status_warning(page: Page):
    language = Language.objects.create(iso_code="afr", name="Afrikaans")
    wordnet = Wordnet.objects.create(name="Toets Woordnet", language=language)
    pos = PartOfSpeech.objects.create(name="noun")
    synset = Synset.objects.create(
        definition="'n Toets synset", wordnet=wordnet, pos=pos
    )
    page.goto(reverse("editor:synset_detail", kwargs={"pk": synset.pk}))

    status = page.get_by_role("group", name="Synset status")
    status.get_by_text("Complete", exact=True).click()

    expect(page.get_by_text("This synset may not be complete:")).to_be_visible()


@pytest.fixture
def status_request(page: Page, logged_in):
    language = Language.objects.create(iso_code="afr", name="Afrikaans")
    wordnet = Wordnet.objects.create(name="Toets Woordnet", language=language)
    pos = PartOfSpeech.objects.create(name="noun")
    synset = Synset.objects.create(wordnet=wordnet, pos=pos, status=Synset.Status.DRAFT)
    page.goto(reverse("editor:synset_detail", kwargs={"pk": synset.pk}))
    return (
        page.locator(".status-control"),
        reverse("editor:synset_status_htmx", kwargs={"pk": synset.pk}),
    )


@pytest.mark.parametrize("failure", ["500", "404", "proxy", "network"])
def test_status_request_failure(page: Page, status_request, failure):
    control, url = status_request
    error = page.get_by_role("alert")
    title = page.title()
    # Roll back to a newly confirmed value, not just the page's initial status.
    control.get_by_text("Stub", exact=True).click()
    expect(control.get_by_role("radio", name="Stub", exact=True)).to_have_js_property(
        "defaultChecked", True
    )

    def fail_request(route):
        if failure == "404":
            # Exercise Django's real missing-object response and error template.
            missing_url = reverse("editor:synset_status_htmx", kwargs={"pk": 0})
            route.fulfill(
                response=route.fetch(url=route.request.url.replace(url, missing_url))
            )
        elif failure == "500":
            route.fulfill(
                status=500,
                content_type="text/html",
                body=render_to_string("500.html"),
            )
        elif failure == "network":
            route.abort("failed")
        else:
            route.fulfill(
                status=502,
                content_type="text/html",
                body="<h1>Private proxy details</h1>",
            )

    expect(error).to_be_hidden()
    page.route(f"**{url}", fail_request, times=1)
    control.get_by_text("Complete", exact=True).click()
    expect(error).to_be_visible()
    if failure in ("500", "404"):
        expect(error).to_contain_text(f"({failure})")
        if failure == "404":
            expect(error).to_contain_text(
                "This content may have been deleted or changed since you opened "
                "the page. Please reload the page."
            )
            reload_link = error.get_by_role("link", name="Reload page")
            expect(reload_link).to_be_visible()
            expect(reload_link).to_have_attribute("href", "")
    elif failure == "network":
        expect(error).to_contain_text("Network error")
    else:
        expect(error).to_have_text("Request failed. Please try again.")
        expect(page.get_by_text("Private proxy details")).to_have_count(0)
    expect(control.get_by_role("radio", name="Stub", exact=True)).to_be_checked()
    expect(page).to_have_title(title)


@pytest.mark.parametrize("failure", ["network", "500"])
def test_unrelated_request_does_not_clear_error(page: Page, status_request, failure):
    control, url = status_request
    error = page.locator("#request-error")

    def fail_request(route):
        if failure == "network":
            route.abort("failed")
        else:
            route.fulfill(
                status=500,
                content_type="text/html",
                body=render_to_string("500.html"),
            )

    page.route(f"**{url}", fail_request, times=1)
    control.get_by_text("Complete", exact=True).click()
    expect(error).to_contain_text("Network error" if failure == "network" else "(500)")

    page.get_by_role("button", name="Add relation", exact=True).click()
    expect(page.get_by_placeholder("Search synsets…")).to_be_visible()
    expect(error).to_be_visible()
    expect(control.get_by_role("radio", name="Draft", exact=True)).to_be_checked()

    control.get_by_text("Stub", exact=True).click()
    expect(control.get_by_role("radio", name="Stub", exact=True)).to_have_js_property(
        "defaultChecked", True
    )
    expect(error).to_be_hidden()
    expect(error).to_be_empty()


def test_request_error_transitions(page: Page, status_request):
    control, url = status_request
    error = page.get_by_role("alert")
    page.route(f"**{url}", lambda route: route.abort("failed"), times=1)
    control.get_by_text("Complete", exact=True).click()
    expect(error).to_contain_text("Network error")

    message = "You can't create this while X."
    page.route(
        f"**{url}",
        lambda route: route.fulfill(
            status=409,
            content_type="text/html",
            body=render_to_string(
                "base_error.html",
                {"error_title": "Cannot create", "error_message": message},
            ),
        ),
        times=1,
    )
    control.get_by_text("Complete", exact=True).click()
    expect(error).to_have_text(f"Cannot create {message}")
    expect(error).to_have_count(1)
    expect(control.get_by_role("radio", name="Draft", exact=True)).to_be_checked()

    control.get_by_text("Complete", exact=True).click()
    expect(error).to_be_hidden()
    # Real success retains the status warning and force-save behaviour.
    expect(page.get_by_text("This synset may not be complete:")).to_be_visible()
    control.get_by_role("button", name="Set to Complete anyway").click()
    expect(control.get_by_role("radio", name="Complete", exact=True)).to_be_checked()
    expect(page.get_by_text("This synset may not be complete:")).to_have_count(0)


@pytest.mark.parametrize(
    "motion, success_status", [("reduce", 204), ("no-preference", 200)]
)
def test_repeated_network_failure_and_pending_retry(
    page: Page, status_request, motion, success_status
):
    control, url = status_request
    page.emulate_media(reduced_motion=motion)
    error = page.locator("#request-error")
    error.evaluate("""error => {
        window.errorScrolls = 0;
        error.scrollIntoView = () => window.errorScrolls++;
    }""")
    page.route(f"**{url}", lambda route: route.abort("failed"), times=1)
    control.get_by_text("Complete", exact=True).click()
    expect(error).to_contain_text("Network error")
    error.evaluate("error => window.originalMessage = error.firstChild")

    # Check feedback while each intercepted retry is still pending.
    def fail_retry(route):
        expect(error).to_be_visible()
        route.abort("failed")

    page.route(f"**{url}", fail_retry, times=1)
    with page.expect_event("requestfailed", predicate=lambda r: r.url.endswith(url)):
        control.get_by_text("Complete", exact=True).click()
    expect(control.get_by_role("radio", name="Draft", exact=True)).to_be_checked()
    expect(error).to_have_class("alert alert-danger request-error-repeat")
    assert error.evaluate("error => error.firstChild === window.originalMessage")
    assert page.evaluate("window.errorScrolls") == 1
    expect(error).to_have_css(
        "animation-name", "none" if motion == "reduce" else "request-error-repeat"
    )

    def succeed_retry(route):
        expect(error).to_be_visible()
        route.fulfill(status=success_status)

    page.route(f"**{url}", succeed_retry, times=1)
    with page.expect_response(lambda response: response.url.endswith(url)):
        control.get_by_text("Complete", exact=True).click()
    expect(error).to_be_hidden()
    expect(error).to_be_empty()
    assert page.evaluate("window.errorScrolls") == 1


@pytest.mark.parametrize("invalid_first", [False, True])
def test_definition_submission_after_logout_in_another_tab(
    page: Page, status_request, logged_in, base_url, invalid_first
):
    # status_request has opened the synset with the fixture's authenticated session.
    detail_url = page.url.removeprefix(base_url)
    return_url = detail_url
    if invalid_first:
        page.locator('[name="definition"]').fill("")
        page.get_by_role("button", name="Save", exact=True).click()
        expect(page.locator('[name="definition"]')).to_have_class(
            "form-control is-invalid"
        )
        return_url = detail_url + "definition/"
        expect(page).to_have_url(f"{base_url}{return_url}")
    page.locator('[name="definition"]').fill("An unsaved definition")

    other_tab = page.context.new_page()
    other_tab.goto(detail_url)
    other_tab.get_by_role("button", name="Logout", exact=True).click()
    other_tab.close()
    page.get_by_role("button", name="Save", exact=True).click()
    expect(page.locator('[name="next"]')).to_have_value(return_url)
    expect(page.get_by_role("alert")).to_contain_text("Your submission was not saved")
    logged_in.set_password("test-password")
    logged_in.save()
    page.locator('[name="username"]').fill(logged_in.username)
    page.locator('[name="password"]').fill("test-password")
    page.get_by_role("button", name="Log in", exact=True).click()
    expect(page).to_have_url(f"{base_url}{detail_url}")
    expect(page.locator('[name="definition"]')).to_have_value("")


@pytest.mark.usefixtures("logged_in")
def test_add_usage_example_focuses_textarea(page: Page):
    # The add form starts with a hidden input, which can't take focus
    language = Language.objects.create(iso_code="afr", name="Afrikaans")
    wordnet = Wordnet.objects.create(name="Toets Woordnet", language=language)
    pos = PartOfSpeech.objects.create(name="noun")
    synset = Synset.objects.create(
        definition="'n Toets synset", wordnet=wordnet, pos=pos
    )
    word = Word.objects.create(text="toets", pos=pos, language=language)
    Sense.objects.create(word=word, synset=synset)
    page.goto(reverse("editor:synset_detail", kwargs={"pk": synset.pk}))

    page.get_by_role("button", name="Add usage example").click()

    expect(page.get_by_role("textbox", name="Example for “toets”")).to_be_focused()


@pytest.mark.usefixtures("logged_in")
@pytest.mark.parametrize(
    "viewport, above",
    [("mobile", True), ("small_screen", False), ("desktop", False)],
)
def test_filters_position_by_viewport(page: Page, viewport, above):
    # Narrow: above the list, which needs the page's full width. Wide: beside it.
    page.set_viewport_size(VIEWPORTS[viewport])
    page.goto(reverse("editor:browse_synsets"))

    filters = page.get_by_role("region", name="Filters").bounding_box()
    # The first part of Browse's list
    search = page.get_by_role("region", name="Search form").bounding_box()
    if above:
        assert filters["y"] + filters["height"] <= search["y"]
    else:
        assert filters["x"] >= search["x"] + search["width"]
