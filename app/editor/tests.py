from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from html import unescape
from threading import Event
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth.models import User
from django.contrib.messages import constants as message_constants
from django.contrib.messages import get_messages
from django.contrib.messages.storage.base import Message
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.db.models import Q
from django.template.loader import render_to_string
from django.test import Client, SimpleTestCase, TestCase, TransactionTestCase
from django.test.html import parse_html
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape, strip_tags

from editor.filters import SynsetFilter
from editor.models import Assignment
from editor.templatetags.editor import highlight
from editor.views import (
    _can_edit,
    _copied_synsets,
    _goal_not_reached_message,
    _guess_source_synset,
    _lock,
    _normalise_word_text,
    _pos_not_allowed_error,
    _synset_examples,
)
from lex.concerns import CONCERN_MODELS
from lex.models import (
    Language,
    PartOfSpeech,
    Relation,
    RelationType,
    Sense,
    SenseExample,
    Synset,
    SynsetExample,
    Word,
    Wordnet,
)

# Shared query counts for assertNumQueries. Update them here when a view's
# queries change

# Every view test in EditorViewTest is logged in:
# fetch session
# fetch user
LOGIN_QUERIES = 2

# One exists() per concern (synset, word and relation)
CONCERN_CHECKS = sum(len(model.objects.concerns()) for model in CONCERN_MODELS.values())

# fetch synset (with related objects)
# relations of the synset
# senses of the synset
# non-empty synset examples
# open assignments of the synset, with their users (the lock)
# concern checks
SYNSET_DETAIL_QUERIES = 5 + CONCERN_CHECKS

# relations of the synset
# senses with words
# concern checks
RELATIONS_SECTION_QUERIES = 2 + CONCERN_CHECKS


class FrontPageTest(SimpleTestCase):
    def test_front_page(self):
        response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "editor/front_page.html")
        self.assertContains(response, f'href="{reverse("editor:browse_synsets")}"')


class NormaliseWordTextTest(SimpleTestCase):
    def test_tidies_whitespace(self):
        self.assertEqual(_normalise_word_text("  toets   woord "), "toets woord")

    def test_composes_characters(self):
        # "e" + combining acute accent (NFD) becomes one "é" (NFC)
        self.assertEqual(_normalise_word_text("cafe\u0301"), "caf\u00e9")


class HighlightTextTest(SimpleTestCase):
    def test_re_escaping(self):
        self.assertEqual(
            highlight("text with accidental regex .*", ".*"),
            "text with accidental regex <strong>.*</strong>",
        )
        self.assertEqual(
            highlight("abr", "."),
            "abr",
        )

    def test_html_escaping(self):
        self.assertEqual(
            highlight("text with <script>XSS</script>", "with"),
            "text <strong>with</strong> &lt;script&gt;XSS&lt;/script&gt;",
        )
        self.assertEqual(
            highlight("text with <script>", "<script>"),
            "text with <strong>&lt;script&gt;</strong>",
        )
        self.assertEqual(
            highlight("text with <script>", "scr"),
            "text with &lt;<strong>scr</strong>ipt&gt;",
        )
        self.assertEqual(
            highlight("xin'wana", "xin'w"),
            "<strong>xin&#x27;w</strong>ana",
        )
        self.assertEqual(
            highlight("ku endla ximbhovana eka xin'wana", "x"),
            "ku endla <strong>x</strong>imbhovana eka <strong>x</strong>in&#x27;wana",
        )

    def test_case_issues(self):
        self.assertEqual(
            highlight("haystack with needle", "needle"),
            "haystack with <strong>needle</strong>",
        )
        self.assertEqual(
            highlight("haystack with NEEDLE", "needle"),
            "haystack with <strong>NEEDLE</strong>",
        )
        self.assertEqual(
            highlight("haystack with needle", "NEEDLE"),
            "haystack with <strong>needle</strong>",
        )


class AboutPageTest(SimpleTestCase):
    def test_about_page(self):
        response = self.client.get(reverse("editor:about"))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "editor/about.html")
        self.assertContains(response, "<title>About — AfWN Editor</title>")
        self.assertContains(response, "About the African Wordnet Project")
        self.assertContains(response, "https://africanwordnet.wordpress.com/")
        self.assertContains(response, "https://sadilar.org/en/unisa/")
        self.assertContains(response, "About SADiLaR")
        self.assertContains(response, "https://github.com/SADiLaR/wordnet_platform/")
        self.assertContains(response, "Marissa Griesel")
        self.assertContains(response, 'let name = "Marissa.Griesel";')
        self.assertContains(response, 'let domain = "nwu.ac.za";')
        self.assertContains(response, 'id="contact-email"', count=1)
        self.assertContains(response, 'document.getElementById("contact-email")')
        self.assertContains(
            response, "emailElt.href = `mailto:${email}?subject=African+Wordnet+query`;"
        )
        self.assertNotContains(response, "SADiLaR conducted an audit")

    def test_about_url(self):
        self.assertEqual(reverse("editor:about"), "/about/")


class MessagesTest(SimpleTestCase):
    def test_alert_classes(self):
        # Bootstrap calls Django's "error" level "danger"; the others keep their tag
        html = render_to_string(
            "editor/base.html",
            {
                "messages": [
                    Message(message_constants.ERROR, "Iets het misgeloop"),
                    Message(message_constants.WARNING, "Pas op"),
                ]
            },
        )
        self.assertInHTML(
            '<div class="alert alert-danger" role="alert">Iets het misgeloop</div>',
            html,
        )
        self.assertInHTML(
            '<div class="alert alert-warning" role="alert">Pas op</div>', html
        )


class FooterTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="testuser", password="password")

    def test_authentication_urls(self):
        self.assertEqual(reverse("login"), "/login/")
        self.assertEqual(reverse("logout"), "/logout/")

    def test_footer_for_logged_out_user(self):
        response = self.client.get(reverse("editor:front_page"))

        self.assertContains(response, f'href="{reverse("editor:about")}"')
        self.assertContains(response, f'href="{reverse("login")}"')
        self.assertNotContains(response, f'href="{reverse("admin:index")}"')
        self.assertNotContains(response, f'action="{reverse("logout")}"')

    def test_footer_for_logged_in_user(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse("editor:front_page"))

        self.assertContains(response, f'href="{reverse("editor:about")}"')
        self.assertContains(response, f'href="{reverse("admin:index")}"')
        self.assertContains(response, f'action="{reverse("logout")}"')
        self.assertContains(response, 'name="csrfmiddlewaretoken"')
        self.assertContains(response, '<button type="submit"')
        self.assertNotContains(response, f'<a href="{reverse("logout")}"')
        self.assertNotContains(response, f'href="{reverse("login")}"')

    def test_logout_does_not_accept_get(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse("logout"))

        self.assertEqual(response.status_code, 405)

    def test_logout_accepts_post(self):
        self.client.force_login(self.user)

        response = self.client.post(reverse("logout"))

        self.assertRedirects(response, reverse("editor:front_page"))
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_login_page(self):
        response = self.client.get(reverse("login"))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "registration/login.html")


class LoginRequiredTest(TestCase):
    def setUp(self):
        language = Language.objects.create(iso_code="afr", name="Afrikaans")
        wordnet = Wordnet.objects.create(name="Toets Wordnet", language=language)
        pos = PartOfSpeech.objects.create(name="noun")
        self.synset = Synset.objects.create(
            definition="'n Toets synset", wordnet=wordnet, pos=pos
        )
        self.detail_url = reverse("editor:synset_detail", kwargs={"pk": self.synset.pk})
        self.definition_url = reverse(
            "editor:synset_definition", kwargs={"pk": self.synset.pk}
        )

    def test_page_redirects_anonymous_user_to_login(self):
        # No queries: without a session cookie, there is no session or user to load
        with self.assertNumQueries(0):
            response = self.client.get(self.detail_url)

        # Also fetches the login page, so it must be open
        self.assertRedirects(response, f"{reverse('login')}?next={self.detail_url}")

    def test_normal_posts_return_to_referer_without_saving(self):
        self.enterContext(self.settings(SOURCE_WORDNET_ID=self.synset.wordnet_id))
        target_wordnet = Wordnet.objects.create(
            name="Target Wordnet", language=self.synset.wordnet.language
        )
        for name in (
            "synset_definition",
            "delete_synset",
            "create_stub",
            "add_sense_htmx",
        ):
            with self.subTest(operation=name):
                count = Synset.objects.count()
                history_count = Synset.history.count()
                response = self.client.post(
                    reverse(f"editor:{name}", kwargs={"pk": self.synset.pk}),
                    {
                        "definition": "Should not be saved",
                        "wordnet": target_wordnet.pk,
                        "pos": self.synset.pos_id,
                        "next": "//evil.example/",
                    },
                    headers={"Referer": f"http://testserver{self.detail_url}"},
                )
                login_url = f"{reverse('login')}?next={self.detail_url}"
                self.assertRedirects(response, login_url, fetch_redirect_response=False)
                # The warning is available on the login page, before another edit.
                self.assertContains(
                    self.client.get(login_url),
                    "Your submission was not saved. Please log in and try again.",
                )
                self.synset.refresh_from_db()
                self.assertEqual(self.synset.definition, "'n Toets synset")
                self.assertEqual(Synset.objects.count(), count)
                self.assertEqual(Synset.history.count(), history_count)

    def test_invalid_definition_then_session_expiry_returns_to_detail_after_login(self):
        self.enterContext(self.settings(SOURCE_WORDNET_ID=0))
        user = User.objects.create_user(username="tester", password="test-password")
        self.client.force_login(user)
        history_count = self.synset.history.count()

        response = self.client.post(self.definition_url, {"definition": ""})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["definition_form"].errors)

        # Expire the stored session while leaving the browser's cookie in place.
        self.client.session.flush()
        response = self.client.post(
            self.definition_url,
            {"definition": "Should not be saved"},
            headers={"Referer": f"http://testserver{self.definition_url}"},
        )
        login_url = f"{reverse('login')}?next={self.definition_url}"
        self.assertRedirects(response, login_url, fetch_redirect_response=False)
        self.assertContains(
            self.client.get(login_url),
            "Your submission was not saved. Please log in and try again.",
        )

        response = self.client.post(
            login_url,
            {
                "username": user.username,
                "password": "test-password",
                "next": self.definition_url,
            },
            follow=True,
        )
        self.assertEqual(
            response.redirect_chain,
            [(self.definition_url, 302), (self.detail_url, 302)],
        )
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "editor/synset_detail.html")
        self.assertEqual(
            response.context["definition_form"]["definition"].value(), "'n Toets synset"
        )
        self.synset.refresh_from_db()
        self.assertEqual(self.synset.definition, "'n Toets synset")
        self.assertEqual(self.synset.history.count(), history_count)

    def test_normal_post_falls_back_for_missing_or_unsafe_referer(self):
        for referer in (
            None,
            "",
            "https://evil.example/",
            "//evil.example/",
            "javascript:alert(1)",
            "http://[invalid/",
            "http:///missing-host/",
            "http://testserver/",  # HTTPS requests must not return to HTTP.
        ):
            with self.subTest(referer=referer):
                response = self.client.post(
                    f"{self.definition_url}?next={self.detail_url}",
                    {"definition": "Should not be saved", "next": self.detail_url},
                    headers={"Referer": referer} if referer is not None else {},
                    secure=True,
                )
                self.assertRedirects(
                    response,
                    f"{reverse('login')}?next={reverse('editor:front_page')}",
                    fetch_redirect_response=False,
                )
        self.synset.refresh_from_db()
        self.assertEqual(self.synset.definition, "'n Toets synset")

    def test_normal_post_new_synset_returns_to_local_referer(self):
        destination = reverse("editor:new_synset") + "?wordnet=1"
        response = self.client.post(
            f"{reverse('editor:new_synset')}?next=//evil.example/",
            {"next": "//evil.example/"},
            headers={"Referer": f"https://testserver{destination}"},
            secure=True,
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(urlsplit(response.url).path, reverse("login"))
        self.assertEqual(
            parse_qs(urlsplit(response.url).query), {"next": [destination]}
        )

    def test_htmx_redirects_anonymous_user_to_login_and_saves_nothing(self):
        with self.assertNumQueries(0):
            response = self.client.post(
                self.definition_url,
                {"definition": "'n Nuwe definisie"},
                headers={
                    "HX-Request": "true",
                    "HX-Current-URL": f"http://testserver{self.detail_url}",
                },
            )

        # After login, return directly to the synset detail page.
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response["HX-Redirect"], f"{reverse('login')}?next={self.detail_url}"
        )
        self.synset.refresh_from_db()
        self.assertEqual(self.synset.definition, "'n Toets synset")

    def test_htmx_login_redirect_ignores_page_on_other_site(self):
        with self.assertNumQueries(0):
            response = self.client.post(
                self.definition_url,
                {"definition": "'n Nuwe definisie"},
                headers={
                    "HX-Request": "true",
                    "HX-Current-URL": f"https://example.com{self.detail_url}",
                },
            )

        self.assertEqual(response["HX-Redirect"], reverse("login"))

    def test_htmx_login_redirect_without_current_url(self):
        response = self.client.post(
            self.definition_url,
            {"definition": "Should not be saved"},
            headers={"HX-Request": "true"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["HX-Redirect"], reverse("login"))

    def test_health_is_open(self):
        # The front page and About are open too: FrontPageTest and AboutPageTest
        # request them without logging in
        with self.assertNumQueries(0):
            response = self.client.get(reverse("health"))

        self.assertEqual(response.status_code, 200)


class EditorViewTest(TestCase):
    def setUp(self):
        # Every editor view needs login, except a few open pages
        self.user = User.objects.create_user(username="testuser")
        self.client.force_login(self.user)

        # No wordnet has pk 0, so none of the test wordnets is the source wordnet
        # unless a test makes it one. Otherwise, when a test runs on its own, its
        # first wordnet gets pk 1, the default, and its synsets are read-only.
        self.enterContext(self.settings(SOURCE_WORDNET_ID=0))

        language = Language.objects.create(iso_code="afr", name="Afrikaans")
        self.wordnet = Wordnet.objects.create(name="Toets Wordnet", language=language)
        self.wordnet_2 = Wordnet.objects.create(
            name="'n Ander Toets Wordnet", language=language
        )
        self.pos_noun = PartOfSpeech.objects.create(name="noun")
        self.pos_verb = PartOfSpeech.objects.create(name="verb")

        self.synset_a = Synset.objects.create(
            display_name="Toets",
            definition="'n Toets synset",
            wordnet=self.wordnet,
            pos=self.pos_noun,
        )
        self.synset_b = Synset.objects.create(
            definition="Nog 'n toets synset",
            wordnet=self.wordnet,
            pos=self.pos_verb,
            princeton_id="12345678-a",
            status=Synset.Status.DRAFT,
        )
        self.synset_c = Synset.objects.create(
            definition="'n Addisionele toets synset",
            wordnet=self.wordnet,
            pos=self.pos_noun,
        )

        self.synset_d = Synset.objects.create(
            display_name="Toets Twee",
            definition="'n Synset in die tweede wordnet",
            wordnet=self.wordnet_2,
            pos=self.pos_verb,
            princeton_id="12345678-n",
            status=Synset.Status.COMPLETE,
        )

        self.synset_e = Synset.objects.create(
            definition="'n Synset met 'n kopie van 'n ander woordnet",
            wordnet=self.wordnet,
            pos=self.pos_noun,
            copied_from=self.synset_d,
        )

        self.synset_f = Synset.objects.create(
            definition="'n Synset met 'n Princeton ID van 'n ander woordnet",
            wordnet=self.wordnet,
            pos=self.pos_noun,
            princeton_id="12345678-n",
        )

        self.word_1 = Word.objects.create(
            text="toets woord", pos=self.pos_noun, language=language
        )

        self.sense_1 = Sense.objects.create(word=self.word_1, synset=self.synset_b)

        self.sense_2 = Sense.objects.create(word=self.word_1, synset=self.synset_c)

        self.sense_example = SenseExample.objects.create(
            text="Hierdie is 'n toets.", sense=self.sense_1
        )

        self.relation_type = RelationType.objects.create(name="hyper", allowed=True)
        self._legacy_type = RelationType.objects.create(name="cause", allowed=False)
        self.rel1 = Relation.objects.create(
            synset_from=self.synset_e,
            synset_to=self.synset_f,
            type=self.relation_type,
        )

        self.rel2 = Relation.objects.create(
            synset_from=self.synset_c,
            synset_to=self.synset_b,
            type=self.relation_type,
        )

    def _get_browse_url(self):
        return reverse("editor:browse_synsets")

    def _get_synset_detail_url(self, synset_obj):
        return reverse("editor:synset_detail", kwargs={"pk": synset_obj.pk})

    def _get_synset_detail_url_nonexist(self):
        return reverse("editor:synset_detail", kwargs={"pk": 99999})

    def _get_synset_status_htmx_url(self, synset_obj):
        return reverse("editor:synset_status_htmx", kwargs={"pk": synset_obj.pk})

    def _get_synset_status_htmx_url_nonexist(self):
        return reverse("editor:synset_status_htmx", kwargs={"pk": 99999})

    def _get_synset_definition_url(self, synset_obj):
        return reverse("editor:synset_definition", kwargs={"pk": synset_obj.pk})

    def _get_synset_definition_url_nonexist(self):
        return reverse("editor:synset_definition", kwargs={"pk": 99999})

    def _get_delete_synset_example_url(self, synset_obj, example_obj):
        return reverse(
            "editor:delete_synset_example_htmx",
            kwargs={"synset_pk": synset_obj.pk, "pk": example_obj.pk},
        )

    def _get_add_relation_form_url(self, synset_obj):
        return reverse("editor:add_relation_form_htmx", kwargs={"pk": synset_obj.pk})

    def _get_search_synset_url(self, wordnet_id):
        return reverse("editor:search_synsets_htmx", kwargs={"pk": wordnet_id})

    def _get_add_relation_url(self, synset_obj):
        return reverse("editor:add_relation_htmx", kwargs={"pk": synset_obj.pk})

    def _get_clear_url(self):
        return reverse("editor:clear_htmx")

    def test_browse_synsets(self):
        # The Source column's link checked below
        self.assertEqual(self.synset_e.copied_from_id, self.synset_d.pk)
        # Queries:
        # LOGIN_QUERIES
        # count the synsets, for the pagination
        # fetch the page of synsets
        # list the wordnets, for the filters
        # list the parts of speech, for the filters
        with self.assertNumQueries(LOGIN_QUERIES + 4):
            response = self.client.get(self._get_browse_url())
        self.assertEqual(response.status_code, 200)
        # The link to create a synset only appears after a search
        self.assertNotContains(response, self._get_new_synset_url())
        # synset_d's URL appears twice: its own row links to it, and so does
        # synset_e's Source column, since synset_e was copied from it
        self.assertContains(
            response, f'href="{self._get_synset_detail_url(self.synset_d)}"', count=2
        )
        # Browse has two Reset buttons: one beside the search box, and one under the
        # filters, from the shared layout. Both link to this page without the filters.
        self.assertInHTML(
            f'<a href="{self._get_browse_url()}" class="btn btn-secondary">Reset</a>',
            response.content.decode(),
            count=2,
        )

    def test_synsets_wordnet_filter(self):
        data = {"wordnet": [self.wordnet.id]}
        wn_filter = SynsetFilter(data=data)
        qs = wn_filter.qs
        self.assertEqual(qs.count(), 5)
        self.assertIn(self.synset_a, qs)
        self.assertNotIn(self.synset_d, qs)

    def test_synsets_pos_filter(self):
        data = {"pos": [self.pos_noun.id]}
        pos_filter = SynsetFilter(data=data)
        qs = pos_filter.qs
        self.assertEqual(qs.count(), 4)
        self.assertIn(self.synset_a, qs)
        self.assertNotIn(self.synset_b, qs)

    def test_synsets_status_filter(self):
        data = {"status": [Synset.Status.COMPLETE]}
        status_filter = SynsetFilter(data=data)
        qs = status_filter.qs
        self.assertEqual(qs.count(), 1)
        self.assertIn(self.synset_d, qs)
        self.assertNotIn(self.synset_b, qs)

    def test_combined_filters(self):
        data = {
            "wordnet": [self.wordnet_2.id],
            "pos": [self.pos_verb.id],
            "status": [Synset.Status.COMPLETE],
        }
        synset_filter = SynsetFilter(data=data)
        qs = synset_filter.qs
        self.assertEqual(qs.count(), 1)
        self.assertIn(self.synset_d, qs)
        self.assertNotIn(self.synset_b, qs)

    def test_browse_synsets_search(self):
        with self.assertNumQueries(LOGIN_QUERIES + 4):
            response = self.client.get(self._get_browse_url(), {"search": "toets"})
        self.assertEqual(response.status_code, 200)

    def test_browse_new_synset_link(self):
        params = {
            "search": "toets",
            "wordnet": [self.wordnet.pk, self.wordnet_2.pk],
            "pos": [self.pos_verb.pk],
        }
        # Queries:
        # LOGIN_QUERIES
        # fetch the ticked part of speech, to check it's a choice
        # fetch the ticked wordnets, to check they're choices
        # then as in test_browse_synsets
        # (the link adds none: it's built from the URL)
        with self.assertNumQueries(LOGIN_QUERIES + 6):
            response = self.client.get(self._get_browse_url(), params)
        url = urlsplit(response.context["new_synset_url"])
        self.assertEqual(url.path, self._get_new_synset_url())
        # The one ticked POS is passed on; the two ticked wordnets aren't
        self.assertEqual(parse_qs(url.query), {"pos": [str(self.pos_verb.pk)]})
        self.assertContains(response, f'href="{escape(url.geturl())}"')

    def test_search_filter_definition(self):
        data = {"search": "Addisionele"}
        synset_filter = SynsetFilter(data=data)
        qs = synset_filter.qs
        self.assertEqual(qs.count(), 1)
        self.assertEqual(qs.first(), self.synset_c)

    def test_search_synset_by_pk(self):
        data = {"search": self.synset_a.pk}
        synset_filter = SynsetFilter(data=data)
        qs = synset_filter.qs
        self.assertEqual(qs.count(), 1)
        self.assertIn(self.synset_a, qs)
        self.assertNotIn(self.synset_b, qs)

    def test_search_filter_order(self):
        data = {"search": "toets"}
        self.sense_3 = Sense.objects.create(word=self.word_1, synset=self.synset_a)
        synset_filter = SynsetFilter(data=data)
        qs = synset_filter.qs
        self.assertEqual(qs.count(), 3)
        self.assertEqual(qs[0], self.synset_a)
        self.assertEqual(qs[1], self.synset_b)
        self.assertEqual(qs[2], self.synset_c)

    def test_search_filter_combined(self):
        data = {
            "search": "toets",
            "wordnet": [self.wordnet.id],
        }
        synset_filter = SynsetFilter(data=data)
        qs = synset_filter.qs
        self.assertEqual(qs.count(), 3)
        self.assertIn(self.synset_a, qs)
        self.assertNotIn(self.synset_d, qs)
        with self.assertNumQueries(LOGIN_QUERIES + 5):
            response = self.client.get(self._get_browse_url(), data)
        self.assertEqual(response.status_code, 200)

    def test_search_unaccent(self):
        self.synset_a.definition = "Die bokkie blêr"
        self.synset_a.save(update_fields=["definition"])
        data = {
            "search": "bler",
        }
        synset_filter = SynsetFilter(data=data)
        qs = synset_filter.qs
        self.assertEqual(qs.count(), 1)
        self.assertIn(self.synset_a, qs)

    def _html_elements(self, root):
        """Every element in the tree under `root` (from parse_html), root included."""
        elements = [root]
        while elements:
            element = elements.pop()
            yield element
            elements.extend(c for c in element.children if not isinstance(c, str))

    def _oob_element(self, response, selector):
        """The one element in `response` that HTMX swaps out-of-band into `selector`."""
        elements = [
            element
            for element in self._html_elements(parse_html(response.content.decode()))
            if dict(element.attributes).get("hx-swap-oob") == f"outerHTML:{selector}"
        ]
        self.assertEqual(len(elements), 1, f"Out-of-band swaps into {selector}")
        return elements[0]

    def _element_with_class(self, response, css_class):
        """The one element in `response` with `css_class`, or None if there's none."""
        elements = [
            element
            for element in self._html_elements(parse_html(response.content.decode()))
            if css_class in dict(element.attributes).get("class", "").split()
        ]
        self.assertLessEqual(len(elements), 1, f"Elements with class {css_class}")
        return elements[0] if elements else None

    def _cancel_target(self, response):
        """What the Cancel button of the one search bar in `response` empties."""
        clear_url = self._get_clear_url()
        (button,) = [
            element
            for element in self._html_elements(parse_html(response.content.decode()))
            if dict(element.attributes).get("hx-get") == clear_url
        ]
        return dict(button.attributes)["hx-target"]

    def _text(self, element):
        """The text of an element that holds only text."""
        (text,) = element.children
        self.assertIsInstance(text, str)
        return text

    def _heading(self, response):
        """The text of the page's heading."""
        heading = self._element_with_class(response, "synset-heading")
        self.assertIsNotNone(heading, "No heading")
        return self._text(heading)

    def _oob_heading(self, response):
        """The text of the out-of-band heading."""
        return self._text(self._oob_element(response, ".synset-heading"))

    def _oob_status(self, response):
        """The status that the out-of-band status control shows as selected."""
        control = self._oob_element(response, ".status-control")
        checked = [
            dict(element.attributes)
            for element in self._html_elements(control)
            if "checked" in dict(element.attributes)
        ]
        self.assertEqual(len(checked), 1, "Selected statuses")
        # The radio buttons' ids end in their status, e.g. "status-3-draft".
        # Read their value instead once they have one (they use hx-vals now).
        return checked[0]["id"].rsplit("-", 1)[1]

    def test_synset_detail_existing_no_princeton(self):
        # Four words: one more than display_name holds, which the heading lists in full
        for text in ["delta", "alfa", "charlie", "bravo"]:
            word = Word.objects.create(
                text=text, pos=self.pos_noun, language=self.wordnet.language
            )
            Sense.objects.create(word=word, synset=self.synset_a)
        self.synset_a.refresh_from_db()
        self.assertEqual(self.synset_a.display_name, "alfa, bravo, charlie, ...")
        # Queries:
        # LOGIN_QUERIES
        # SYNSET_DETAIL_QUERIES
        # fetch non-empty sense examples
        with self.assertNumQueries(LOGIN_QUERIES + SYNSET_DETAIL_QUERIES + 1):
            response = self.client.get(self._get_synset_detail_url(self.synset_a))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["synset"], self.synset_a)
        self.assertEqual(self._heading(response), "alfa, bravo, charlie, delta")
        # Not in the source wordnet: editable, with a status control and danger zone
        self.assertFalse(response.context["readonly"])
        self.assertIsNotNone(self._element_with_class(response, "status-control"))
        self.assertContains(response, "Danger zone")
        # Words can be added
        self.assertContains(response, self._get_search_words_url(self.synset_a))

    def test_synset_examples(self):
        # The old tool left synset examples with empty text; they're left out
        SynsetExample.objects.create(synset=self.synset_a, text="")
        SynsetExample.objects.create(synset=self.synset_a, text="Tweede voorbeeld")
        SynsetExample.objects.create(synset=self.synset_a, text="Eerste voorbeeld")
        SynsetExample.objects.create(synset=self.synset_b, text="Ander synset")
        # Queries:
        # synset examples of synset_a, non-empty, alphabetical
        with self.assertNumQueries(1):
            texts = [example.text for example in _synset_examples(self.synset_a)]
        self.assertEqual(texts, ["Eerste voorbeeld", "Tweede voorbeeld"])

    def test_synset_detail_no_synset_examples_section_when_all_empty(self):
        SynsetExample.objects.create(synset=self.synset_a, text="")
        self.assertTrue(self.synset_a.synsetexample_set.exists())
        # Queries:
        # LOGIN_QUERIES
        # SYNSET_DETAIL_QUERIES
        # (no Princeton ID, so no source synset guess)
        with self.assertNumQueries(LOGIN_QUERIES + SYNSET_DETAIL_QUERIES):
            response = self.client.get(self._get_synset_detail_url(self.synset_a))
        self.assertIsNone(self._element_with_class(response, "synset-examples"))

    def test_synset_detail_pos_not_allowed(self):
        synset = self._synset_with_pos_not_allowed()
        # Queries:
        # LOGIN_QUERIES
        # SYNSET_DETAIL_QUERIES
        with self.assertNumQueries(LOGIN_QUERIES + SYNSET_DETAIL_QUERIES + 1):
            response = self.client.get(self._get_synset_detail_url(synset))
        # No word search, but the reason. The same text as the views' error.
        self.assertNotContains(response, self._get_search_words_url(synset))
        self.assertContains(response, escape(_pos_not_allowed_error(synset)))
        self.assertContains(
            response,
            "Change its part of speech in the “danger zone” below if you have permission "
            "to edit this synset.",
        )

    def test_synset_detail_existing_with_princeton(self):
        self.assertEqual(self.synset_f.display_name, "")
        # Queries:
        # LOGIN_QUERIES
        # SYNSET_DETAIL_QUERIES
        # guess source synset by Princeton ID
        with self.assertNumQueries(LOGIN_QUERIES + SYNSET_DETAIL_QUERIES + 1):
            response = self.client.get(self._get_synset_detail_url(self.synset_f))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._heading(response), "Synset (no words)")

    def test_synset_detail_non_existing(self):
        with self.assertNumQueries(LOGIN_QUERIES + 1):
            response = self.client.get(self._get_synset_detail_url_nonexist())
        self.assertEqual(response.status_code, 404)

    def test_synset_detail_senses_excludes_other_synsets(self):
        response = self.client.get(self._get_synset_detail_url(self.synset_b))
        self.assertQuerySetEqual(
            response.context["senses"],
            [self.sense_1],
            ordered=False,
        )

    def test_guess_source_synset(self):
        # A synset with the old tool's form of synset_d's Princeton ID
        old_id_synset = Synset.objects.create(
            definition="'n Gemigreerde synset",
            wordnet=self.wordnet,
            pos=self.pos_verb,
            princeton_id=f"ENG20-{self.synset_d.princeton_id}",
        )
        with self.settings(SOURCE_WORDNET_ID=self.wordnet_2.pk):
            existing = _guess_source_synset(self.synset_f)
            no_match = _guess_source_synset(self.synset_b)
            no_princeton_id = _guess_source_synset(self.synset_a)
            not_itself = _guess_source_synset(self.synset_d)
            old_id = _guess_source_synset(old_id_synset)
        self.assertEqual(existing, self.synset_d)
        self.assertEqual(no_match, None)
        self.assertEqual(no_princeton_id, None)
        self.assertEqual(not_itself, None)
        self.assertEqual(old_id, None)

    def test_guess_source_synset_view_existing(self):
        # Queries:
        # LOGIN_QUERIES
        # SYNSET_DETAIL_QUERIES
        # guess source synset by Princeton ID
        # relations of synset_d
        # senses of synset_d
        # synset examples of synset_d
        with self.assertNumQueries(LOGIN_QUERIES + SYNSET_DETAIL_QUERIES + 4):
            with self.settings(SOURCE_WORDNET_ID=self.wordnet_2.pk):
                response = self.client.get(self._get_synset_detail_url(self.synset_f))
            self.assertEqual(
                response.context["source_card"]["source_synset"], self.synset_d
            )

    def test_copied_source_synset(self):
        # Queries:
        # LOGIN_QUERIES
        # SYNSET_DETAIL_QUERIES
        # relations of synset_d
        # senses of synset_d
        # synset examples of synset_d
        with self.assertNumQueries(LOGIN_QUERIES + SYNSET_DETAIL_QUERIES + 3):
            with self.settings(SOURCE_WORDNET_ID=self.wordnet_2.pk):
                response = self.client.get(self._get_synset_detail_url(self.synset_e))
            self.assertEqual(
                response.context["source_card"]["source_synset"], self.synset_d
            )

    def test_synset_detail_no_relations(self):
        # synset_a has no relations and no source synset (no Princeton ID, not copied)
        self.assertFalse(
            Relation.objects.filter(
                Q(synset_from=self.synset_a) | Q(synset_to=self.synset_a)
            ).exists()
        )
        self.assertIsNone(self.synset_a.copied_from_id)
        self.assertIsNone(self.synset_a.princeton_id)
        # Queries:
        # LOGIN_QUERIES
        # SYNSET_DETAIL_QUERIES
        # (no source synset: nothing linked, and no Princeton ID to guess from)
        with self.assertNumQueries(LOGIN_QUERIES + SYNSET_DETAIL_QUERIES):
            response = self.client.get(self._get_synset_detail_url(self.synset_a))
        self.assertContains(response, "No relations.", count=1)
        # The working card can still add one
        self.assertContains(
            response,
            reverse("editor:add_relation_form_htmx", kwargs={"pk": self.synset_a.pk}),
        )

    def test_synset_detail_source_card_readonly(self):
        # Both cards share _synset_card_body.html; only the working card is editable
        self.assertEqual(self.synset_e.copied_from_id, self.synset_d.pk)
        # synset_e has a relation (rel1); synset_d, its source, has none
        self.assertTrue(Relation.objects.filter(synset_from=self.synset_e).exists())
        self.assertFalse(
            Relation.objects.filter(
                Q(synset_from=self.synset_d) | Q(synset_to=self.synset_d)
            ).exists()
        )
        # Each card shows its own synset's examples
        SynsetExample.objects.create(synset=self.synset_e, text="Werkvoorbeeld")
        SynsetExample.objects.create(synset=self.synset_d, text="Bronvoorbeeld")
        # Queries:
        # LOGIN_QUERIES
        # SYNSET_DETAIL_QUERIES
        # relations of synset_d (_source_synset_card_context)
        # senses of synset_d (none, so no example prefetch)
        # synset examples of synset_d
        with self.assertNumQueries(LOGIN_QUERIES + SYNSET_DETAIL_QUERIES + 3):
            with self.settings(SOURCE_WORDNET_ID=self.wordnet_2.pk):
                response = self.client.get(self._get_synset_detail_url(self.synset_e))
        self.assertContains(response, escape(self.synset_d.definition))
        # The copied synsets card is only for synsets in the source wordnet
        self.assertTemplateNotUsed(response, "editor/snippets/_copied_synsets.html")
        # One definition form: the working card's
        self.assertContains(response, 'name="definition"', count=1)
        # Only the source card has no relations to show
        self.assertContains(response, "No relations.", count=1)
        source_card = str(self._element_with_class(response, "source-synset"))
        self.assertIn("Bronvoorbeeld", source_card)
        self.assertNotIn("Werkvoorbeeld", source_card)
        self.assertContains(response, "Werkvoorbeeld", count=1)
        # Only a link or unlink highlights the card
        self.assertNotContains(response, "just-saved")
        # No word search or relation form for the source synset
        for url_name in ("search_words_htmx", "add_relation_form_htmx"):
            self.assertNotContains(
                response, reverse(f"editor:{url_name}", kwargs={"pk": self.synset_d.pk})
            )
            self.assertContains(
                response, reverse(f"editor:{url_name}", kwargs={"pk": self.synset_e.pk})
            )

    def _post_link_synset(self, synset_obj, target_pk):
        with self.settings(SOURCE_WORDNET_ID=self.wordnet_2.pk):
            return self.client.post(
                reverse("editor:link_synset_htmx", kwargs={"pk": synset_obj.pk}),
                {"target_pk": target_pk},
            )

    def _assert_source_card(self, response, state):
        # The source card's border, header and actions in a state: "linked",
        # "suggested" or "none". For the card snippet only: on the full page, the
        # working card has a border of its own.
        actions = {
            "linked": ["Change", "Unlink"],
            "suggested": ["Link", "Search other"],
            "none": ["Search"],
        }[state]
        for label in ("Change", "Unlink", "Link", "Search other", "Search"):
            expected = 1 if label in actions else 0
            self.assertContains(response, f">{label}</button>", count=expected)
        if state == "linked":
            self.assertContains(response, "border-info", count=1)
        else:
            self.assertContains(response, "border-secondary-subtle", count=1)
        # A linked or suggested source (synset_d, in every test that uses this) shows
        # its wordnet in the title, which links to its page; only a suggestion is marked
        has_source = int(state != "none")
        title_link = (
            f'<a href="{self._get_synset_detail_url(self.synset_d)}">'
            f"Source synset in {escape(str(self.wordnet_2))}</a>"
        )
        self.assertContains(response, title_link, count=has_source, html=True)
        self.assertContains(response, ">Suggested<", count=int(state == "suggested"))
        self.assertContains(
            response, "No source synset linked.", count=int(state == "none")
        )

    def test_link_source_synset(self):
        self.synset_a.refresh_from_db()
        self.assertIsNone(self.synset_a.copied_from)
        self.assertEqual(self.synset_a.status, Synset.Status.STUB)
        # The target is in the source wordnet, as a real source synset would be
        self.assertEqual(self.synset_d.wordnet_id, self.wordnet_2.pk)
        # synset_a is a noun, synset_d a verb. The source wordnet gets its own
        # language, so the warning can name both.
        self.assertNotEqual(self.synset_a.pos_id, self.synset_d.pos_id)
        english = Language.objects.create(iso_code="eng", name="English")
        Wordnet.objects.filter(pk=self.wordnet_2.pk).update(language=english)
        # Queries:
        # LOGIN_QUERIES
        # fetch synset_a (with pos, wordnet__language)
        # open assignments of the synset, with their users (the lock)
        # fetch synset_d (target, with pos, wordnet__language)
        # update synset_a
        # insert history record
        # relations of synset_d (_source_synset_card_context)
        # senses of synset_d (none, so no example prefetch)
        with self.assertNumQueries(LOGIN_QUERIES + 8):
            response = self._post_link_synset(self.synset_a, self.synset_d.pk)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "editor/snippets/_source_synset.html")
        self.assertTemplateNotUsed(response, "editor/synset_detail.html")
        self.assertEqual(response.context["card"]["source_synset"], self.synset_d)
        self._assert_source_card(response, "linked")
        self.assertContains(response, "just-saved", count=1)
        # A different part of speech warns, but doesn't block the link
        self.assertContains(
            response,
            "Different parts of speech: Afrikaans <strong>(noun)</strong> "
            "vs English <strong>(verb)</strong>.",
        )
        self.synset_a.refresh_from_db()
        self.assertEqual(self.synset_a.copied_from_id, self.synset_d.pk)
        # Linking isn't a change to the synset's content
        self.assertEqual(self.synset_a.status, Synset.Status.STUB)

    def test_link_source_synset_same_pos(self):
        noun_source = Synset.objects.create(
            definition="'n Selfstandige naamwoord in die tweede wordnet",
            wordnet=self.wordnet_2,
            pos=self.pos_noun,
        )
        self.assertEqual(self.synset_a.pos_id, noun_source.pos_id)
        # Queries:
        # LOGIN_QUERIES
        # fetch synset_a (with pos, wordnet__language)
        # open assignments of the synset, with their users (the lock)
        # fetch noun_source (target, with pos, wordnet__language)
        # update synset_a
        # insert history record
        # relations of noun_source (_source_synset_card_context)
        # senses of noun_source (none, so no example prefetch)
        with self.assertNumQueries(LOGIN_QUERIES + 8):
            response = self._post_link_synset(self.synset_a, noun_source.pk)
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Different parts of speech")

    def test_link_source_synset_not_in_source_wordnet(self):
        # The security test: synset_c is in the working wordnet, not the source one
        self.assertNotEqual(self.synset_c.wordnet_id, self.wordnet_2.pk)
        self.assertIsNone(self.synset_a.copied_from_id)
        # Queries:
        # LOGIN_QUERIES
        # fetch synset_a (with pos, wordnet__language)
        # open assignments of the synset, with their users (the lock)
        # fetch synset_c (target, filtered on the source wordnet: no match)
        with self.assertNumQueries(LOGIN_QUERIES + 3):
            response = self._post_link_synset(self.synset_a, self.synset_c.pk)
        self.assertEqual(response.status_code, 404)
        self.synset_a.refresh_from_db()
        self.assertIsNone(self.synset_a.copied_from_id)

    def test_link_source_synset_itself(self):
        # synset_d is in the source wordnet, so only the exclude() stops this
        self.assertEqual(self.synset_d.wordnet_id, self.wordnet_2.pk)
        self.assertIsNone(self.synset_d.copied_from_id)
        # Queries:
        # LOGIN_QUERIES
        # fetch synset_d (with pos, wordnet__language)
        # open assignments of the synset, with their users (the lock)
        # fetch synset_d as target (excluded: no match)
        with self.assertNumQueries(LOGIN_QUERIES + 3):
            response = self._post_link_synset(self.synset_d, self.synset_d.pk)
        self.assertEqual(response.status_code, 404)
        self.synset_d.refresh_from_db()
        self.assertIsNone(self.synset_d.copied_from_id)

    def test_link_source_synset_already_linked(self):
        self.assertEqual(self.synset_e.copied_from_id, self.synset_d.pk)
        history_count = self.synset_e.history.count()
        # Queries:
        # LOGIN_QUERIES
        # fetch synset_e (with pos, wordnet__language)
        # open assignments of the synset, with their users (the lock)
        # fetch synset_d (target, with pos, wordnet__language)
        # (no update or history record: nothing changed)
        # relations of synset_d (_source_synset_card_context)
        # senses of synset_d (none, so no example prefetch)
        # Only this count checks that the card reuses the fetched target, rather than
        # loading synset_e's source, its wordnet, language and POS again
        with self.assertNumQueries(LOGIN_QUERIES + 6):
            response = self._post_link_synset(self.synset_e, self.synset_d.pk)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["card"]["source_synset"], self.synset_d)
        # Every save adds a history record, so an unchanged count means no save
        self.assertEqual(self.synset_e.history.count(), history_count)
        # Nothing changed, but the card still shows the click was handled
        self._assert_source_card(response, "linked")
        self.assertContains(response, "just-saved", count=1)

    def test_unlink_source_synset(self):
        self.assertEqual(self.synset_e.copied_from_id, self.synset_d.pk)
        self.assertEqual(self.synset_e.status, Synset.Status.STUB)
        # No Princeton ID, so there's no suggestion to fall back to
        self.assertIsNone(self.synset_e.princeton_id)
        history_count = self.synset_e.history.count()
        # Queries:
        # LOGIN_QUERIES
        # fetch synset_e (with pos, wordnet__language)
        # open assignments of the synset, with their users (the lock)
        # (an empty target_pk: no target to fetch)
        # update synset_e
        # insert history record
        # (no guess: no Princeton ID)
        with self.assertNumQueries(LOGIN_QUERIES + 4):
            response = self._post_link_synset(self.synset_e, "")
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "editor/snippets/_source_synset.html")
        self.assertIsNone(response.context["card"]["source_synset"])
        self._assert_source_card(response, "none")
        self.assertContains(response, "just-saved", count=1)
        self.synset_e.refresh_from_db()
        self.assertIsNone(self.synset_e.copied_from_id)
        self.assertEqual(self.synset_e.history.count(), history_count + 1)
        # Unlinking isn't a change to the synset's content
        self.assertEqual(self.synset_e.status, Synset.Status.STUB)

    def test_unlink_source_synset_falls_back_to_suggestion(self):
        # synset_f's Princeton ID matches synset_d, but it's linked to another source
        other_source = Synset.objects.create(
            definition="'n Ander bron in die tweede wordnet",
            wordnet=self.wordnet_2,
            pos=self.pos_noun,
        )
        Synset.objects.filter(pk=self.synset_f.pk).update(copied_from=other_source)
        self.synset_f.refresh_from_db()
        self.assertEqual(self.synset_f.copied_from_id, other_source.pk)
        with self.settings(SOURCE_WORDNET_ID=self.wordnet_2.pk):
            self.assertEqual(_guess_source_synset(self.synset_f), self.synset_d)
        # Queries:
        # LOGIN_QUERIES
        # fetch synset_f (with pos, wordnet__language)
        # open assignments of the synset, with their users (the lock)
        # update synset_f
        # insert history record
        # guess the source synset (finds synset_d, with pos, wordnet__language)
        # relations of synset_d (_source_synset_card_context)
        # synset examples of synset_d (_synset_card_body.html)
        # senses of synset_d (none, so no example prefetch)
        with self.assertNumQueries(LOGIN_QUERIES + 8):
            response = self._post_link_synset(self.synset_f, "")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["card"]["source_synset"], self.synset_d)
        self._assert_source_card(response, "suggested")
        self.assertContains(response, "just-saved", count=1)
        self.synset_f.refresh_from_db()
        self.assertIsNone(self.synset_f.copied_from_id)

    def test_unlink_source_synset_not_linked(self):
        self.assertIsNone(self.synset_a.copied_from_id)
        self.assertIsNone(self.synset_a.princeton_id)
        history_count = self.synset_a.history.count()
        # Queries:
        # LOGIN_QUERIES
        # fetch synset_a (with pos, wordnet__language)
        # open assignments of the synset, with their users (the lock)
        # (no update or history record: nothing was linked)
        # (no guess: no Princeton ID)
        with self.assertNumQueries(LOGIN_QUERIES + 2):
            response = self._post_link_synset(self.synset_a, "")
        self.assertEqual(response.status_code, 200)
        self._assert_source_card(response, "none")
        # Every save adds a history record, so an unchanged count means no save
        self.assertEqual(self.synset_a.history.count(), history_count)

    def test_synset_detail_in_source_wordnet(self):
        # synset_d is in the source wordnet. Its copies are synset_e (linked) and
        # synset_f (same Princeton ID, not linked), both in self.wordnet, the only
        # other wordnet.
        self.assertEqual(self.synset_d.wordnet_id, self.wordnet_2.pk)
        self.assertEqual(self.synset_e.copied_from_id, self.synset_d.pk)
        self.assertIsNone(self.synset_f.copied_from_id)
        self.assertEqual(self.synset_f.princeton_id, self.synset_d.princeton_id)
        self.assertEqual(set(Wordnet.objects.all()), {self.wordnet, self.wordnet_2})
        # synset_d has no words: outside the source wordnet, a QA warning
        self.assertTrue(
            any(
                concern["qs"].filter(pk=self.synset_d.pk).exists()
                for concern in Synset.objects.concerns()
            )
        )
        # Queries:
        # LOGIN_QUERIES
        # fetch synset_d (with pos, wordnet, language, and the same for copied_from)
        # relations of synset_d (_synset_card_context)
        # copies of synset_d, with their wordnets (_copied_synsets)
        # wordnets for the stub dropdown (_copies_card_context)
        # synset examples of synset_d (template)
        # senses of synset_d (none, so no example prefetch)
        # (no concern checks: a source synset gets no QA warnings)
        # (no source card: no guess, no source relations or senses)
        with self.assertNumQueries(LOGIN_QUERIES + 6):
            with self.settings(SOURCE_WORDNET_ID=self.wordnet_2.pk):
                response = self.client.get(self._get_synset_detail_url(self.synset_d))
        # Read-only: the working card has no edit controls, and there's no QA card,
        # status control or danger zone
        self.assertTrue(response.context["readonly"])
        self.assertTemplateUsed(response, "editor/snippets/_working_synset.html")
        self.assertNotContains(response, 'name="definition"')
        for url_name in ("search_words_htmx", "add_relation_form_htmx"):
            self.assertNotContains(
                response, reverse(f"editor:{url_name}", kwargs={"pk": self.synset_d.pk})
            )
        self.assertEqual(response.context["concerns"], [])
        self.assertNotContains(response, "QA Warnings")
        self.assertIsNone(self._element_with_class(response, "status-control"))
        self.assertNotContains(response, "Danger zone")
        # The copied synsets card takes the source card's place
        self.assertTemplateNotUsed(response, "editor/snippets/_source_synset.html")
        self.assertTemplateUsed(response, "editor/snippets/_copied_synsets.html")
        # The source synset context returned early: no source synset was looked up
        self.assertIn("copies_card", response.context)
        self.assertNotIn("source_synset", response.context)
        # Both copies are linked; only synset_f, which isn't linked, is a suggestion
        for copy in (self.synset_e, self.synset_f):
            self.assertContains(response, self._get_synset_detail_url(copy))
        self.assertContains(response, "Suggested", count=1)
        # Every wordnet but the source has a copy, so there's no form to create one
        self.assertNotContains(
            response, reverse("editor:create_stub", kwargs={"pk": self.synset_d.pk})
        )

    def test_copied_synsets(self):
        # synset_d is in the source wordnet. synset_e is linked to it; synset_f only
        # shares its Princeton ID. Both are in self.wordnet.
        self.assertEqual(self.synset_e.copied_from_id, self.synset_d.pk)
        self.assertIsNone(self.synset_f.copied_from_id)
        self.assertEqual(self.synset_f.princeton_id, self.synset_d.princeton_id)
        # A copy in a wordnet whose name sorts before self.wordnet's
        first_wordnet = Wordnet.objects.create(
            name="Eerste Toets Wordnet", language=self.wordnet.language
        )
        self.assertLess(first_wordnet.name, self.wordnet.name)
        first_copy = Synset.objects.create(
            definition="'n Kopie in die eerste wordnet",
            wordnet=first_wordnet,
            pos=self.pos_verb,
            copied_from=self.synset_d,
        )
        # Not copies: another synset in the source wordnet with the same Princeton ID,
        # a synset linked to that one (so it's not a suggestion for synset_d), and a
        # synset with the old tool's form of the ID
        duplicate = Synset.objects.create(
            definition="'n Duplikaat in die bronwordnet",
            wordnet=self.wordnet_2,
            pos=self.pos_verb,
            princeton_id=self.synset_d.princeton_id,
        )
        Synset.objects.create(
            definition="'n Kopie van die duplikaat",
            wordnet=first_wordnet,
            pos=self.pos_verb,
            princeton_id=self.synset_d.princeton_id,
            copied_from=duplicate,
        )
        Synset.objects.create(
            definition="'n Gemigreerde synset",
            wordnet=first_wordnet,
            pos=self.pos_verb,
            princeton_id=f"ENG20-{self.synset_d.princeton_id}",
        )
        # Queries:
        # copies of synset_d, with their wordnets: reading a copy's wordnet, as the
        # card does, takes no query of its own
        with self.assertNumQueries(1):
            with self.settings(SOURCE_WORDNET_ID=self.wordnet_2.pk):
                copied_synsets = list(_copied_synsets(self.synset_d))
                wordnet_names = [copy.wordnet.name for copy in copied_synsets]
        # By wordnet name, then display name (all empty here), then pk
        self.assertEqual(copied_synsets, [first_copy, self.synset_e, self.synset_f])
        self.assertEqual(
            wordnet_names, [first_wordnet.name, self.wordnet.name, self.wordnet.name]
        )

    def test_synset_detail_no_copies(self):
        # A source synset without a Princeton ID, so _copied_synsets() looks for linked
        # copies only. Without that check, it would filter on princeton_id=None, which
        # Django turns into IS NULL: every unlinked synset without a Princeton ID, like
        # synset_a, would be listed as a copy.
        synset = Synset.objects.create(
            definition="'n Bronsynset sonder kopieë",
            wordnet=self.wordnet_2,
            pos=self.pos_noun,
        )
        self.assertIsNone(self.synset_a.princeton_id)
        self.assertIsNone(self.synset_a.copied_from_id)
        # The source wordnet and one other, which can have a stub
        self.assertEqual(set(Wordnet.objects.all()), {self.wordnet_2, self.wordnet})
        # Queries:
        # LOGIN_QUERIES
        # fetch synset (with pos, wordnet, language, and the same for copied_from)
        # relations of synset (_synset_card_context)
        # copies of synset (_copied_synsets)
        # wordnets without a copy, to decide whether to show the form
        # synset examples of synset (template)
        # senses of synset (none, so no example prefetch)
        # wordnets without a copy, for the wordnet dropdown (template)
        # allowed parts of speech, for the POS dropdown (template)
        with self.assertNumQueries(LOGIN_QUERIES + 8):
            with self.settings(SOURCE_WORDNET_ID=self.wordnet_2.pk):
                response = self.client.get(self._get_synset_detail_url(synset))
        self.assertEqual(response.context["copies_card"]["copies"], [])
        self.assertContains(response, "Not copied to any wordnet yet.")
        # Every wordnet but the source can have a stub
        self.assertEqual(
            response.context["copies_card"]["stub_wordnets"], [self.wordnet]
        )
        self.assertContains(
            response, reverse("editor:create_stub", kwargs={"pk": synset.pk})
        )
        self.assertContains(
            response,
            f'<option value="{self.wordnet.pk}">{self.wordnet}</option>',
            html=True,
        )
        # The POS dropdown starts with the source's POS; the other one isn't selected
        self.assertEqual(synset.pos, self.pos_noun)
        self.assertContains(
            response,
            f'<option value="{self.pos_noun.pk}" selected>{self.pos_noun}</option>',
            html=True,
        )
        self.assertContains(
            response,
            f'<option value="{self.pos_verb.pk}">{self.pos_verb}</option>',
            html=True,
        )

    def _post_create_stub(self, synset_obj, wordnet_pk, pos_pk):
        with self.settings(SOURCE_WORDNET_ID=self.wordnet_2.pk):
            return self.client.post(
                reverse("editor:create_stub", kwargs={"pk": synset_obj.pk}),
                {"wordnet": wordnet_pk, "pos": pos_pk},
            )

    def test_create_stub(self):
        # synset_d is in the source wordnet, and new_wordnet has no copy of it
        self.assertEqual(self.synset_d.wordnet_id, self.wordnet_2.pk)
        new_wordnet = Wordnet.objects.create(
            name="Nuwe Toets Wordnet", language=self.wordnet.language
        )
        self.assertFalse(Synset.objects.filter(wordnet=new_wordnet).exists())
        # The user chose a POS other than the source's
        self.assertNotEqual(self.synset_d.pos, self.pos_noun)
        # Queries:
        # LOGIN_QUERIES
        # fetch synset_d, checking it's in the source wordnet
        # fetch new_wordnet, checking it's not the source wordnet (form)
        # fetch the POS, checking it's allowed (form)
        # look for a copy of synset_d in new_wordnet (none)
        # insert the stub
        # insert its history record
        with self.assertNumQueries(LOGIN_QUERIES + 6):
            response = self._post_create_stub(
                self.synset_d, new_wordnet.pk, self.pos_noun.pk
            )
        stub = Synset.objects.get(wordnet=new_wordnet)
        self.assertRedirects(
            response, self._get_synset_detail_url(stub), fetch_redirect_response=False
        )
        self.assertEqual(stub.pos, self.pos_noun)
        self.assertEqual(stub.princeton_id, self.synset_d.princeton_id)
        self.assertEqual(stub.copied_from_id, self.synset_d.pk)
        self.assertEqual(stub.status, Synset.Status.STUB)
        self.assertEqual(stub.definition, "")
        self.assertEqual(stub.history.count(), 1)

    def test_create_stub_existing_copy(self):
        # new_wordnet has a migrated synset with synset_d's Princeton ID, never linked.
        # It counts as a copy, and has the chosen POS, so it's opened instead of
        # creating a second one.
        new_wordnet = Wordnet.objects.create(
            name="Nuwe Toets Wordnet", language=self.wordnet.language
        )
        migrated = Synset.objects.create(
            definition="'n Gemigreerde synset",
            wordnet=new_wordnet,
            pos=self.pos_verb,
            princeton_id=self.synset_d.princeton_id,
        )
        synset_count = Synset.objects.count()
        # Queries:
        # LOGIN_QUERIES
        # fetch synset_d, checking it's in the source wordnet
        # fetch new_wordnet, checking it's not the source wordnet (form)
        # fetch the POS, checking it's allowed (form)
        # look for a copy of synset_d in new_wordnet (found: migrated)
        with self.assertNumQueries(LOGIN_QUERIES + 4):
            response = self._post_create_stub(
                self.synset_d, new_wordnet.pk, self.pos_verb.pk
            )
        self.assertRedirects(
            response,
            self._get_synset_detail_url(migrated),
            fetch_redirect_response=False,
        )
        self.assertEqual(Synset.objects.count(), synset_count)

    def test_create_stub_existing_copy_other_pos(self):
        # new_wordnet has a copy of synset_d, but it's a verb, and the user chose noun.
        # It isn't opened, and no second copy is made: the user is sent back to
        # synset_d with a message.
        new_wordnet = Wordnet.objects.create(
            name="Nuwe Toets Wordnet", language=self.wordnet.language
        )
        Synset.objects.create(
            definition="'n Kopie as werkwoord",
            wordnet=new_wordnet,
            pos=self.pos_verb,
            copied_from=self.synset_d,
        )
        synset_count = Synset.objects.count()
        # Queries:
        # LOGIN_QUERIES
        # fetch synset_d, checking it's in the source wordnet
        # fetch new_wordnet, checking it's not the source wordnet (form)
        # fetch the POS, checking it's allowed (form)
        # look for a copy of synset_d in new_wordnet (found, with another POS)
        with self.assertNumQueries(LOGIN_QUERIES + 4):
            response = self._post_create_stub(
                self.synset_d, new_wordnet.pk, self.pos_noun.pk
            )
        self.assertRedirects(
            response,
            self._get_synset_detail_url(self.synset_d),
            fetch_redirect_response=False,
        )
        self.assertEqual(Synset.objects.count(), synset_count)
        expected_message = (
            f"{new_wordnet} already has a copy of this synset with another part of "
            "speech, so no stub was created. The copy is listed under “Copies in other "
            "wordnets”."
        )
        self.assertSequenceEqual(
            [str(message) for message in get_messages(response.wsgi_request)],
            [expected_message],
        )

    def test_create_stub_disallowed_pos(self):
        new_wordnet = Wordnet.objects.create(
            name="Nuwe Toets Wordnet", language=self.wordnet.language
        )
        unknown = PartOfSpeech.objects.create(name="unknown", allowed=False)
        synset_count = Synset.objects.count()
        # Queries:
        # LOGIN_QUERIES
        # fetch synset_d, checking it's in the source wordnet
        # fetch new_wordnet, checking it's not the source wordnet (form)
        # fetch the POS among the allowed ones (form; not found)
        with self.assertNumQueries(LOGIN_QUERIES + 3):
            response = self._post_create_stub(self.synset_d, new_wordnet.pk, unknown.pk)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(Synset.objects.count(), synset_count)

    def test_create_stub_not_from_source_wordnet(self):
        # synset_a isn't in the source wordnet, so it can't be copied
        self.assertNotEqual(self.synset_a.wordnet_id, self.wordnet_2.pk)
        synset_count = Synset.objects.count()
        # Queries:
        # LOGIN_QUERIES
        # fetch synset_a in the source wordnet (not found)
        with self.assertNumQueries(LOGIN_QUERIES + 1):
            response = self._post_create_stub(
                self.synset_a, self.wordnet.pk, self.pos_noun.pk
            )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(Synset.objects.count(), synset_count)

    def test_create_stub_into_source_wordnet(self):
        synset_count = Synset.objects.count()
        # Queries:
        # LOGIN_QUERIES
        # fetch synset_d, checking it's in the source wordnet
        # fetch the source wordnet, excluded as a target (form; not found)
        # fetch the POS, checking it's allowed (form)
        with self.assertNumQueries(LOGIN_QUERIES + 3):
            response = self._post_create_stub(
                self.synset_d, self.wordnet_2.pk, self.pos_verb.pk
            )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(Synset.objects.count(), synset_count)

    def _get_new_synset_url(self):
        return reverse("editor:new_synset")

    def _get_new_synset_page(self, params=None):
        with self.settings(SOURCE_WORDNET_ID=self.wordnet_2.pk):
            return self.client.get(self._get_new_synset_url(), params)

    def _post_new_synset(self, data):
        with self.settings(SOURCE_WORDNET_ID=self.wordnet_2.pk):
            return self.client.post(self._get_new_synset_url(), data)

    def test_new_synset_page(self):
        # Every wordnet but the source wordnet can be chosen, and every allowed POS,
        # each alphabetically. new_wordnet and pos_adjective are created last, so
        # that ordering by pk would put them last.
        new_wordnet = Wordnet.objects.create(
            name="Nuwe Toets Wordnet", language=self.wordnet.language
        )
        pos_adjective = PartOfSpeech.objects.create(name="adjective")
        PartOfSpeech.objects.create(name="multiple", allowed=False)
        # Queries:
        # LOGIN_QUERIES
        # list the wordnets, for the form
        # list the parts of speech, for the form
        with self.assertNumQueries(LOGIN_QUERIES + 2):
            response = self._get_new_synset_page()
        form = response.context["form"]
        self.assertQuerySetEqual(
            form.fields["wordnet"].queryset, [new_wordnet, self.wordnet]
        )
        self.assertQuerySetEqual(
            form.fields["pos"].queryset, [pos_adjective, self.pos_noun, self.pos_verb]
        )

    def test_new_synset_page_prefilled(self):
        # The browse page's link passes on its filters
        # Queries: as in test_new_synset_page
        with self.assertNumQueries(LOGIN_QUERIES + 2):
            response = self._get_new_synset_page(
                {"wordnet": self.wordnet.pk, "pos": self.pos_verb.pk}
            )
        self.assertEqual(
            response.context["form"].initial,
            {"wordnet": str(self.wordnet.pk), "pos": str(self.pos_verb.pk)},
        )

    def test_new_synset(self):
        existing_pks = list(Synset.objects.values_list("pk", flat=True))
        # Queries:
        # LOGIN_QUERIES
        # fetch the chosen wordnet, checking it's not the source wordnet
        # fetch the chosen part of speech
        # insert the synset
        # insert its history record
        with self.assertNumQueries(LOGIN_QUERIES + 4):
            response = self._post_new_synset(
                {"wordnet": self.wordnet.pk, "pos": self.pos_verb.pk}
            )
        synset = Synset.objects.exclude(pk__in=existing_pks).get()
        self.assertRedirects(
            response, self._get_synset_detail_url(synset), fetch_redirect_response=False
        )
        self.assertEqual(synset.wordnet_id, self.wordnet.pk)
        self.assertEqual(synset.pos_id, self.pos_verb.pk)
        self.assertEqual(synset.status, Synset.Status.STUB)
        self.assertEqual(synset.definition, "")
        self.assertIsNone(synset.princeton_id)
        self.assertIsNone(synset.copied_from_id)
        self.assertEqual(synset.history.count(), 1)

    def test_new_synset_in_source_wordnet(self):
        synset_count = Synset.objects.count()
        # Queries:
        # LOGIN_QUERIES
        # fetch the chosen wordnet, excluding the source wordnet (not found)
        # fetch the chosen part of speech
        # list the wordnets, for the form shown again
        # list the parts of speech, for the form shown again
        with self.assertNumQueries(LOGIN_QUERIES + 4):
            response = self._post_new_synset(
                {"wordnet": self.wordnet_2.pk, "pos": self.pos_verb.pk}
            )
        self.assertEqual(Synset.objects.count(), synset_count)
        form = response.context["form"]
        self.assertEqual(list(form.errors), ["wordnet"])
        # The error is shown
        self.assertContains(response, escape(form.errors["wordnet"][0]))

    def test_status_htmx_get(self):
        with self.assertNumQueries(LOGIN_QUERIES + 1):
            response = self.client.get(self._get_synset_status_htmx_url(self.synset_a))
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context.get("warnings"))

    def test_status_htmx_get_nonexist(self):
        with self.assertNumQueries(LOGIN_QUERIES + 1):
            response = self.client.get(self._get_synset_status_htmx_url_nonexist())
        self.assertEqual(response.status_code, 404)

    def test_status_htmx_post_non_complete(self):
        with self.assertNumQueries(LOGIN_QUERIES + 4):
            response = self.client.post(
                self._get_synset_status_htmx_url(self.synset_a),
                {"new_status": Synset.Status.DRAFT},
            )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context.get("warnings"))

        self.synset_a.refresh_from_db()
        self.assertEqual(self.synset_a.status, Synset.Status.DRAFT)

    def test_status_htmx_post_complete_triggers_warning(self):
        with self.subTest("no words, no relations"):
            with self.assertNumQueries(LOGIN_QUERIES + CONCERN_CHECKS + 4):
                response = self.client.post(
                    self._get_synset_status_htmx_url(self.synset_a),
                    {"new_status": Synset.Status.COMPLETE},
                )
            self.assertTrue(response.context["warnings"])
            self.synset_a.refresh_from_db()
            self.assertEqual(self.synset_a.status, Synset.Status.STUB)

        with self.subTest("missing usage example"):
            with self.assertNumQueries(LOGIN_QUERIES + CONCERN_CHECKS + 6):
                response = self.client.post(
                    self._get_synset_status_htmx_url(self.synset_c),
                    {"new_status": Synset.Status.COMPLETE},
                )
            self.assertTrue(response.context["warnings"])
            self.synset_c.refresh_from_db()
            self.assertEqual(self.synset_c.status, Synset.Status.STUB)

    def test_status_htmx_post_complete_force_save(self):
        with self.assertNumQueries(LOGIN_QUERIES + 4):
            response = self.client.post(
                self._get_synset_status_htmx_url(self.synset_a),
                {"new_status": Synset.Status.COMPLETE, "force_save": True},
            )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context.get("warnings"))
        self.synset_a.refresh_from_db()
        self.assertEqual(self.synset_a.status, Synset.Status.COMPLETE)

    def test_status_htmx_post_complete_no_warning_when_complete(self):
        # synset_b's word is a noun; match it so the synset has no concerns
        Synset.objects.filter(pk=self.synset_b.pk).update(pos=self.pos_noun)
        with self.assertNumQueries(LOGIN_QUERIES + CONCERN_CHECKS + 8):
            response = self.client.post(
                self._get_synset_status_htmx_url(self.synset_b),
                {"new_status": Synset.Status.COMPLETE},
            )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context.get("warnings"))
        self.synset_b.refresh_from_db()
        self.assertEqual(self.synset_b.status, Synset.Status.COMPLETE)

    def test_pos_correction_eligibility(self):
        for name in ("unknown", "multiple", "legacy", "noun"):
            for allowed in (False, True):
                with self.subTest(pos=name, allowed=allowed):
                    pos, _ = PartOfSpeech.objects.update_or_create(
                        name=name, defaults={"allowed": allowed}
                    )
                    synset = Synset.objects.create(wordnet=self.wordnet, pos=pos)
                    url = reverse("editor:correct_synset_pos", args=[synset.pk])
                    page = self.client.get(synset.get_absolute_url())
                    self.assertContains(page, f'action="{url}"', count=int(not allowed))
                    if not allowed:
                        select = self._element_with_class(page, "form-select")
                        self.assertEqual(select.name, "select")
                        self.assertSetEqual(
                            {
                                dict(option.attributes)["value"]
                                for option in self._html_elements(select)
                                if option.name == "option"
                            },
                            {""}
                            | {
                                str(pk)
                                for pk in PartOfSpeech.objects.filter(
                                    allowed=True
                                ).values_list("pk", flat=True)
                            },
                        )
                    response = self.client.post(url, {"pos": self.pos_verb.pk})
                    self.assertRedirects(response, synset.get_absolute_url())
                    synset.refresh_from_db()
                    self.assertEqual(
                        synset.pos_id, pos.pk if allowed else self.pos_verb.pk
                    )
                    self.assertEqual(synset.history.count(), 1 if allowed else 2)

    def test_pos_correction_preserves_data(self):
        for name in ("unknown", "multiple"):
            with self.subTest(pos=name):
                synset = self.synset_b
                synset.pos = PartOfSpeech.objects.create(name=name, allowed=False)
                synset.status = Synset.Status.REVIEWED
                synset.copied_from = self.synset_d
                synset.save()
                SynsetExample.objects.create(synset=synset, text="An example")
                before = Synset.objects.values().get(pk=synset.pk)
                related_before = {
                    model: list(model.objects.order_by("pk").values())
                    for model in (Word, Sense, SenseExample, SynsetExample, Relation)
                }
                history_count = synset.history.count()
                response = self.client.post(
                    reverse("editor:correct_synset_pos", args=[synset.pk]),
                    {"pos": self.pos_verb.pk},
                )
                self.assertRedirects(response, synset.get_absolute_url())
                before.update(pos_id=self.pos_verb.pk, status=Synset.Status.DRAFT)
                self.assertEqual(Synset.objects.values().get(pk=synset.pk), before)
                for model, rows in related_before.items():
                    self.assertEqual(list(model.objects.order_by("pk").values()), rows)
                self.assertEqual(synset.history.latest().pos_id, self.pos_verb.pk)
                self.assertEqual(synset.history.latest().history_user, self.user)
                self.assertEqual(synset.history.count(), history_count + 1)

    def test_pos_correction_cannot_be_repeated(self):
        synset = self._synset_with_pos_not_allowed()
        url = reverse("editor:correct_synset_pos", args=[synset.pk])
        self.client.post(url, {"pos": self.pos_verb.pk})
        before = Synset.objects.values().get(pk=synset.pk)
        history_before = list(synset.history.values())
        response = self.client.post(url, {"pos": self.pos_noun.pk}, follow=True)
        self.assertRedirects(response, synset.get_absolute_url())
        self.assertEqual(
            list(get_messages(response.wsgi_request)),
            [
                Message(
                    message_constants.WARNING,
                    "The part of speech has already been changed to “verb” "
                    "and cannot be edited again.",
                )
            ],
        )
        self.assertNotContains(response, f'action="{url}"')
        self.assertEqual(Synset.objects.values().get(pk=synset.pk), before)
        self.assertEqual(list(synset.history.values()), history_before)
        # Invalid data must still fail, even after a correction.
        self.assertEqual(self.client.post(url, {}).status_code, 400)
        self.assertEqual(Synset.objects.values().get(pk=synset.pk), before)
        self.assertEqual(list(synset.history.values()), history_before)

    def test_pos_correction_validates_allowed_replacements(self):
        synset = self._synset_with_pos_not_allowed()
        before = Synset.objects.values().get(pk=synset.pk)
        history_before = list(synset.history.values())
        url = reverse("editor:correct_synset_pos", args=[synset.pk])
        for data in ({}, {"pos": "invalid"}, {"pos": 999999}, {"pos": synset.pos_id}):
            with self.subTest(data=data):
                self.assertEqual(self.client.post(url, data).status_code, 400)
                self.assertEqual(Synset.objects.values().get(pk=synset.pk), before)
                self.assertEqual(list(synset.history.values()), history_before)

    def test_pos_correction_accepts_allowed_replacements_regardless_of_name(self):
        for name in ("unknown", "multiple"):
            with self.subTest(replacement=name):
                target = PartOfSpeech.objects.create(name=name, allowed=True)
                legacy = PartOfSpeech.objects.create(name="legacy", allowed=False)
                synset = Synset.objects.create(wordnet=self.wordnet, pos=legacy)
                response = self.client.post(
                    reverse("editor:correct_synset_pos", args=[synset.pk]),
                    {"pos": target.pk},
                )
                self.assertRedirects(response, synset.get_absolute_url())
                synset.refresh_from_db()
                self.assertEqual(synset.pos_id, target.pk)
                self.assertEqual(synset.status, Synset.Status.DRAFT)
                self.assertEqual(synset.history.latest().pos_id, target.pk)

    def test_pos_correction_permissions_and_source(self):
        synset = self._synset_with_pos_not_allowed()
        disallowed = synset.pos
        url = reverse("editor:correct_synset_pos", args=[synset.pk])
        anonymous = Client().post(url, {"pos": self.pos_verb.pk})
        self.assertEqual(anonymous.status_code, 302)
        self.assertEqual(urlsplit(anonymous.url).path, reverse("login"))
        protected = Client(enforce_csrf_checks=True)
        protected.force_login(self.user)
        self.assertEqual(
            protected.post(url, {"pos": self.pos_verb.pk}).status_code, 403
        )
        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertEqual(
            self.client.post(
                reverse("editor:correct_synset_pos", args=[0]),
                {"pos": self.pos_verb.pk},
            ).status_code,
            404,
        )
        other = User.objects.create_user(username="pos-holder")
        self._assign(synset, other)
        self.assertNotContains(
            self.client.get(synset.get_absolute_url()), f'action="{url}"'
        )
        self.assertEqual(
            self.client.post(url, {"pos": self.pos_verb.pk}).status_code, 403
        )
        synset.refresh_from_db()
        self.assertEqual(synset.pos.name, "unknown")
        self.assertEqual(synset.history.count(), 1)
        self.user.is_staff = True
        self.user.save(update_fields=["is_staff"])
        self.assertEqual(
            self.client.post(url, {"pos": self.pos_verb.pk}).status_code, 302
        )
        # An allowed POS must not turn a permission failure into a stale-form warning.
        self.user.is_staff = False
        self.user.save(update_fields=["is_staff"])
        self.assertEqual(
            self.client.post(url, {"pos": self.pos_noun.pk}).status_code, 403
        )
        self.assertEqual(synset.history.count(), 2)
        source = Synset.objects.create(wordnet=self.wordnet_2, pos=self.pos_noun)
        with self.settings(SOURCE_WORDNET_ID=self.wordnet_2.pk):
            source_url = reverse("editor:correct_synset_pos", args=[source.pk])
            self.assertNotContains(
                self.client.get(source.get_absolute_url()), f'action="{source_url}"'
            )
            for pos in (self.pos_noun, disallowed):
                source.pos = pos
                source.save(update_fields=["pos"])
                before = Synset.objects.values().get(pk=source.pk)
                history_before = list(source.history.values())
                self.assertEqual(
                    self.client.post(
                        source_url,
                        {"pos": self.pos_verb.pk, "wordnet": self.wordnet.pk},
                    ).status_code,
                    400,
                )
                self.assertEqual(Synset.objects.values().get(pk=source.pk), before)
                self.assertEqual(list(source.history.values()), history_before)

    def test_pos_correction_form_on_invalid_definition(self):
        synset = self._synset_with_pos_not_allowed()
        response = self.client.post(
            self._get_synset_definition_url(synset), {"definition": ""}
        )
        self.assertTrue(response.context["definition_form"].errors)
        url = reverse("editor:correct_synset_pos", args=[synset.pk])
        self.assertContains(response, f'action="{url}"')
        self.assertEqual(synset.history.count(), 1)

    def test_definition_post(self):
        new_def = "a complete new definition"
        self.assertEqual(self.synset_a.history.count(), 1)

        # Queries:
        # LOGIN_QUERIES
        # fetch synset_a
        # open assignments of the synset, with their users (the lock)
        # update synset_a
        # insert history record
        with self.assertNumQueries(LOGIN_QUERIES + 4):
            response = self.client.post(
                self._get_synset_definition_url(self.synset_a),
                {"definition": new_def},
            )
        self.assertRedirects(response, self._get_synset_detail_url(self.synset_a))
        self.synset_a.refresh_from_db()
        self.assertEqual(self.synset_a.definition, new_def)
        self.assertEqual(self.synset_a.status, Synset.Status.DRAFT)
        # HistoryRequestMiddleware records who made each edit, which is one reason
        # the editor requires login
        self.assertEqual(self.synset_a.history.count(), 2)
        self.assertEqual(self.synset_a.history.latest().history_user, self.user)

    def test_definition_post_invalid(self):
        old_def = self.synset_e.definition
        self.assertTrue(old_def)
        # Queries (the same as loading the page):
        # LOGIN_QUERIES
        # SYNSET_DETAIL_QUERIES
        # open assignments of the synset, with their users (the lock)
        # relations of synset_d (_source_synset_card_context)
        # senses of synset_d (none, so no example prefetch)
        # synset examples of synset_d
        with self.assertNumQueries(LOGIN_QUERIES + 1 + SYNSET_DETAIL_QUERIES + 3):
            response = self.client.post(
                self._get_synset_definition_url(self.synset_e),
                {"definition": ""},
            )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["definition_form"].errors)
        self.assertEqual(
            response.context["source_card"]["source_synset"], self.synset_d
        )
        self.synset_e.refresh_from_db()
        self.assertEqual(self.synset_e.definition, old_def)

    def test_definition_post_non_existing(self):
        with self.assertNumQueries(LOGIN_QUERIES + 1):
            response = self.client.post(
                self._get_synset_definition_url_nonexist(),
                {"definition": "a new definition"},
            )
        self.assertEqual(response.status_code, 404)

    def test_definition_get_redirects_to_detail(self):
        with self.assertNumQueries(LOGIN_QUERIES + 1):
            response = self.client.get(
                self._get_synset_definition_url(self.synset_a),
            )
        self.assertRedirects(response, self._get_synset_detail_url(self.synset_a))

    def test_delete_synset_example_htmx(self):
        synset_example = SynsetExample.objects.create(
            synset_id=self.synset_a.pk,
            text="Test synset example",
        )
        # Queries:
        # LOGIN_QUERIES
        # fetch synset
        # open assignments of the synset, with their users (the lock)
        # fetch synset example
        # DELETE example
        # INSERT synset example history
        # fetch updated synset example
        with self.assertNumQueries(LOGIN_QUERIES + 6):
            response = self.client.post(
                self._get_delete_synset_example_url(self.synset_a, synset_example)
            )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(SynsetExample.objects.filter(pk=synset_example.pk).exists())

    def test_suggest_relation_htmx_get_no_type(self):
        # Queries:
        # LOGIN_QUERIES
        # fetch synset
        # fetch types (evaluated by _add_relation_new.html)
        with self.assertNumQueries(LOGIN_QUERIES + 2):
            response = self.client.get(self._get_add_relation_form_url(self.synset_a))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "editor/snippets/_add_relation_new.html")
        self.assertIn("types", response.context)
        self.assertContains(response, "hyper")
        self.assertNotContains(response, "cause")
        # Cancel empties the slot the form was loaded into, results included
        self.assertEqual(self._cancel_target(response), "closest .relation-form")

    def test_suggest_relation_htmx_get_with_type(self):
        # Queries:
        # LOGIN_QUERIES
        # fetch synset
        # types not evaluated by _add_relation.html
        with self.assertNumQueries(LOGIN_QUERIES + 2):
            response = self.client.get(
                self._get_add_relation_form_url(self.synset_a),
                {"type": self.relation_type.pk, "direction": "outgoing"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "editor/snippets/_add_relation.html")
        # Cancel empties the slot the form was loaded into, results included
        self.assertEqual(self._cancel_target(response), "closest .relation-form")

    def test_search_synset(self):
        # Queries:
        # LOGIN_QUERIES
        # fetch wordnet
        # all matching synsets
        with self.assertNumQueries(LOGIN_QUERIES + 2):
            response = self.client.get(
                self._get_search_synset_url(self.synset_a.wordnet_id),
                {"q": "toets"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "editor/snippets/_synset_results.html")
        self.assertIsNotNone(response.context["synsets"])

    def test_add_relation_htmx_post_outgoing(self):
        self.assertEqual(self.synset_a.status, Synset.Status.STUB)
        # Queries:
        # LOGIN_QUERIES
        # fetch synset_a
        # open assignments of the synset, with their users (the lock)
        # fetch synset_b (target)
        # fetch rel_type
        # circular exists()
        # duplicate exists()
        # create relation
        # history (relation)
        # status save
        # history (synset)
        # RELATIONS_SECTION_QUERIES
        with self.assertNumQueries(LOGIN_QUERIES + 10 + RELATIONS_SECTION_QUERIES):
            response = self.client.post(
                self._get_add_relation_url(self.synset_a),
                {
                    "type": self.relation_type.pk,
                    "direction": "outgoing",
                    "target_pk": self.synset_b.pk,
                },
            )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(
            Relation.objects.filter(
                synset_from=self.synset_a, synset_to=self.synset_b
            ).exists()
        )
        self.assertEqual(self._oob_status(response), Synset.Status.DRAFT)

    def test_add_relation_htmx_post_incoming(self):
        # Queries:
        # LOGIN_QUERIES
        # fetch synset_a
        # open assignments of the synset, with their users (the lock)
        # fetch synset_b (target)
        # fetch rel_type
        # circular exists()
        # duplicate exists()
        # create relation
        # history (relation)
        # status save
        # history (synset)
        # RELATIONS_SECTION_QUERIES
        with self.assertNumQueries(LOGIN_QUERIES + 10 + RELATIONS_SECTION_QUERIES):
            response = self.client.post(
                self._get_add_relation_url(self.synset_a),
                {
                    "type": self.relation_type.pk,
                    "direction": "incoming",
                    "target_pk": self.synset_b.pk,
                },
            )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(
            Relation.objects.filter(
                synset_from=self.synset_b, synset_to=self.synset_a
            ).exists()
        )

    def test_add_relation_htmx_post_invalid_direction(self):
        # Queries:
        # LOGIN_QUERIES
        # fetch synset_a
        # open assignments of the synset, with their users (the lock)
        # fetch synset_b (target)
        # RELATIONS_SECTION_QUERIES
        with self.assertNumQueries(LOGIN_QUERIES + 3 + RELATIONS_SECTION_QUERIES):
            response = self.client.post(
                self._get_add_relation_url(self.synset_a),
                {
                    "type": self.relation_type.id,
                    "direction": "sideways",
                    "target_pk": self.synset_b.pk,
                },
            )
        self.assertEqual(response.status_code, 200)
        self.assertIn("error", response.context)

    def test_add_relation_htmx_post_different_wordnet(self):
        # Queries:
        # LOGIN_QUERIES
        # fetch synset_a
        # open assignments of the synset, with their users (the lock)
        # fetch synset_d (target)
        # RELATIONS_SECTION_QUERIES
        with self.assertNumQueries(LOGIN_QUERIES + 3 + RELATIONS_SECTION_QUERIES):
            response = self.client.post(
                self._get_add_relation_url(self.synset_a),
                {
                    "type": self.relation_type.pk,
                    "direction": "outgoing",
                    "target_pk": self.synset_d.pk,
                },
            )
        self.assertEqual(response.status_code, 200)
        self.assertIn("error", response.context)

    def test_add_relation_htmx_post_self(self):
        # Queries:
        # LOGIN_QUERIES
        # fetch synset_a
        # open assignments of the synset, with their users (the lock)
        # fetch synset_a (target, same pk)
        # RELATIONS_SECTION_QUERIES
        with self.assertNumQueries(LOGIN_QUERIES + 3 + RELATIONS_SECTION_QUERIES):
            response = self.client.post(
                self._get_add_relation_url(self.synset_a),
                {
                    "type": self.relation_type.pk,
                    "direction": "outgoing",
                    "target_pk": self.synset_a.pk,
                },
            )
        self.assertEqual(response.status_code, 200)
        self.assertIn("error", response.context)

    def test_add_relation_htmx_post_circular(self):
        # synset_c → synset_b (hyper) exists; adding synset_b → synset_c should be caught
        # Queries:
        # LOGIN_QUERIES
        # fetch synset_b
        # open assignments of the synset, with their users (the lock)
        # fetch synset_c (target)
        # fetch rel_type
        # circular exists() → True
        # RELATIONS_SECTION_QUERIES
        with self.assertNumQueries(LOGIN_QUERIES + 5 + RELATIONS_SECTION_QUERIES):
            response = self.client.post(
                self._get_add_relation_url(self.synset_b),
                {
                    "type": self.relation_type.pk,
                    "direction": "outgoing",
                    "target_pk": self.synset_c.pk,
                },
            )
        self.assertEqual(response.status_code, 200)
        self.assertIn("error", response.context)

    def test_delete_relation(self):
        # rel2 is synset_c's only relation, in either direction
        self.assertQuerySetEqual(
            Relation.objects.filter(
                Q(synset_from=self.synset_c) | Q(synset_to=self.synset_c)
            ),
            [self.rel2],
        )
        self.assertEqual(self.synset_c.status, Synset.Status.STUB)
        # Queries:
        # LOGIN_QUERIES
        # get synset
        # open assignments of the synset, with their users (the lock)
        # get relation
        # delete relation
        # create historical relation
        # update synset status
        # create historical synset
        # RELATIONS_SECTION_QUERIES
        with self.assertNumQueries(LOGIN_QUERIES + 7 + RELATIONS_SECTION_QUERIES):
            response = self.client.post(
                reverse(
                    "editor:delete_relation_htmx",
                    kwargs={"synset_pk": self.synset_c.pk, "rel_pk": self.rel2.pk},
                )
            )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Relation.objects.filter(synset_from=self.synset_c).exists())
        # The last relation is gone, so the re-rendered section says so
        self.assertContains(response, "No relations.", count=1)
        # The response brings its own wrapper, which replaces the old one (outerHTML)
        self.assertContains(response, 'class="relations-section"', count=1)
        self.assertEqual(self._oob_status(response), Synset.Status.DRAFT)

        # If someone tries again, it should be acceptable as well:
        response = self.client.post(
            reverse(
                "editor:delete_relation_htmx",
                kwargs={"synset_pk": self.synset_c.pk, "rel_pk": self.rel2.pk},
            )
        )
        self.assertEqual(response.status_code, 200)

    def test_clear_htmx(self):
        with self.assertNumQueries(LOGIN_QUERIES):
            response = self.client.get(self._get_clear_url())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"")

    def _get_search_words_url(self, synset_obj):
        return reverse("editor:search_words_htmx", kwargs={"pk": synset_obj.pk})

    def _get_add_sense_url(self, synset_obj):
        return reverse("editor:add_sense_htmx", kwargs={"pk": synset_obj.pk})

    def _search_words(self, q, synset=None):
        # Queries:
        # LOGIN_QUERIES
        # fetch synset (with wordnet, pos)
        # search words
        # look for the exact text
        with self.assertNumQueries(LOGIN_QUERIES + 3):
            return self.client.get(
                self._get_search_words_url(synset or self.synset_a), {"q": q}
            )

    def _new_word(self, text, pos=None):
        return Word.objects.create(
            text=text, pos=pos or self.pos_noun, language=self.wordnet.language
        )

    def _synset_with_pos_not_allowed(self):
        pos_unknown = PartOfSpeech.objects.create(name="unknown", allowed=False)
        return Synset.objects.create(wordnet=self.wordnet, pos=pos_unknown)

    def test_search_words_htmx_no_create_for_pos_not_allowed(self):
        synset = self._synset_with_pos_not_allowed()
        response = self._search_words("sweeftuig", synset=synset)
        self.assertFalse(response.context["can_create"])
        self.assertContains(response, escape(_pos_not_allowed_error(synset)))

    def test_search_words_htmx_no_query(self):
        # Returns empty response when q is missing
        with self.assertNumQueries(LOGIN_QUERIES):
            response = self.client.get(self._get_search_words_url(self.synset_a))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"")

    def test_search_words_htmx_returns_matching_words(self):
        response = self._search_words("toets")
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "editor/snippets/_word_results.html")
        self.assertContains(response, "<strong>toets</strong> woord", html=True)
        # A partial match doesn't stop the user from creating the word
        self.assertTrue(response.context["can_create"])

    def test_search_words_htmx_excludes_already_linked(self):
        # word_1 is linked to synset_a via a new sense; should not appear in results
        Sense.objects.create(word=self.word_1, synset=self.synset_a)
        response = self._search_words("toets")
        self.assertNotContains(response, self.word_1.text)

    def test_search_words_htmx_only_spaces(self):
        with self.assertNumQueries(LOGIN_QUERIES):
            response = self.client.get(
                self._get_search_words_url(self.synset_a), {"q": "   "}
            )
        self.assertEqual(response.content, b"")

    def test_search_words_htmx_offers_create_without_matches(self):
        response = self._search_words("sweeftuig")
        self.assertTrue(response.context["can_create"])
        self.assertContains(response, 'name="word_text"')
        self.assertContains(response, 'value="sweeftuig"')
        self.assertContains(response, "<strong>sweeftuig</strong> as new noun")

    def test_search_words_htmx_no_create_for_existing_word(self):
        response = self._search_words("toets woord")
        self.assertQuerySetEqual(response.context["words"], [self.word_1])
        self.assertFalse(response.context["can_create"])
        self.assertFalse(response.context["already_linked"])
        self.assertNotContains(response, 'name="word_text"')

    def test_search_words_htmx_create_is_case_sensitive(self):
        self._new_word("iSonto")

        response = self._search_words("isonto")
        self.assertTrue(response.context["can_create"])

    def test_search_words_htmx_create_is_accent_sensitive(self):
        self._new_word("ṱhoho")

        response = self._search_words("thoho")
        self.assertQuerySetEqual(
            response.context["words"], ["ṱhoho"], transform=lambda word: word.text
        )
        self.assertTrue(response.context["can_create"])

    def test_search_words_htmx_create_ignores_other_pos(self):
        self._new_word("hardloop", pos=self.pos_verb)
        response = self._search_words("hardloop")
        self.assertQuerySetEqual(response.context["words"], [])
        self.assertTrue(response.context["can_create"])

    def test_search_words_htmx_word_already_in_synset(self):
        # The search leaves this word out, so say why it isn't offered
        response = self._search_words("toets woord", synset=self.synset_c)
        self.assertQuerySetEqual(response.context["words"], [])
        self.assertFalse(response.context["can_create"])
        self.assertTrue(response.context["already_linked"])
        self.assertContains(response, "is already linked to this synset.")

    def test_search_words_htmx_normalises_text(self):
        response = self._search_words("  toets   woord ")
        self.assertEqual(response.context["q"], "toets woord")
        self.assertQuerySetEqual(response.context["words"], [self.word_1])
        self.assertFalse(response.context["can_create"])

    def test_search_words_htmx_text_too_long(self):
        response = self._search_words("x" * 101)
        self.assertFalse(response.context["can_create"])
        self.assertContains(response, "A word can’t be longer than 100 characters.")

    def test_add_sense_htmx_success(self):
        self.assertEqual(self.synset_a.display_name, "Toets")
        self.assertEqual(self.synset_a.status, Synset.Status.STUB)
        # Queries:
        # LOGIN_QUERIES
        # fetch synset (with wordnet, pos)
        # open assignments of the synset, with their users (the lock)
        # fetch word (with language, pos)
        # get_or_create sense check (SELECT)
        # SAVEPOINT
        # INSERT sense
        # INSERT sense history
        # fetch senses ordered by text (display_name recalculation)
        # UPDATE synset (display_name save)
        # RELEASE SAVEPOINT
        # UPDATE synset (status → draft)
        # INSERT synset history
        # fetch senses with words (context)
        # fetch sense examples (context)
        with self.assertNumQueries(LOGIN_QUERIES + 14):
            response = self.client.post(
                self._get_add_sense_url(self.synset_a),
                {"word_pk": self.word_1.pk},
            )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(
            Sense.objects.filter(word=self.word_1, synset=self.synset_a).exists()
        )
        self.assertEqual(self._oob_heading(response), "toets woord")
        self.assertContains(
            response, "<title>toets woord — AfWN Editor</title>", html=True
        )
        self.assertEqual(self._oob_status(response), Synset.Status.DRAFT)

    def test_add_sense_htmx_wrong_language(self):
        # Queries:
        # fetch synset (with wordnet, pos)
        # open assignments of the synset, with their users (the lock)
        # fetch word (with language, pos)
        # fetch senses (context — synset_a has no senses so no examples query)
        other_language = Language.objects.create(iso_code="zul", name="isiZulu")
        other_word = Word.objects.create(
            text="ikhaya", pos=self.pos_noun, language=other_language
        )
        with self.assertNumQueries(LOGIN_QUERIES + 4):
            response = self.client.post(
                self._get_add_sense_url(self.synset_a),
                {"word_pk": other_word.pk},
            )
        self.assertEqual(response.status_code, 200)
        self.assertIn("error", response.context)
        self.assertFalse(
            Sense.objects.filter(word=other_word, synset=self.synset_a).exists()
        )

    def test_add_sense_htmx_wrong_pos(self):
        # Queries:
        # fetch synset (with wordnet, pos)
        # open assignments of the synset, with their users (the lock)
        # fetch word (with language, pos)
        # fetch senses (context — synset_a has no senses so no examples query)
        wrong_pos_word = Word.objects.create(
            text="toets verb",
            pos=self.pos_verb,
            language=self.wordnet.language,
        )
        with self.assertNumQueries(LOGIN_QUERIES + 4):
            response = self.client.post(
                self._get_add_sense_url(self.synset_a),
                {"word_pk": wrong_pos_word.pk},
            )
        self.assertEqual(response.status_code, 200)
        self.assertIn("error", response.context)
        self.assertFalse(
            Sense.objects.filter(word=wrong_pos_word, synset=self.synset_a).exists()
        )

    def test_add_sense_htmx_duplicate(self):
        # word_1 is already linked to synset_c; adding it again should change nothing
        self.assertEqual(self.synset_c.status, Synset.Status.STUB)
        self.assertEqual(
            Sense.objects.filter(word=self.word_1, synset=self.synset_c).count(), 1
        )
        # Queries:
        # LOGIN_QUERIES
        # fetch synset (with wordnet, pos)
        # open assignments of the synset, with their users (the lock)
        # fetch word (with pos)
        # get_or_create sense check (SELECT)
        # fetch senses with words (context)
        # fetch sense examples (context)
        with self.assertNumQueries(LOGIN_QUERIES + 6):
            response = self.client.post(
                self._get_add_sense_url(self.synset_c),
                {"word_pk": self.word_1.pk},
            )
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response, "<strong>toets woord</strong> is already linked to this synset."
        )
        self.assertEqual(
            Sense.objects.filter(word=self.word_1, synset=self.synset_c).count(), 1
        )
        self.synset_c.refresh_from_db()
        self.assertEqual(self.synset_c.status, Synset.Status.STUB)

    def test_add_sense_htmx_new_word(self):
        self.assertFalse(Word.objects.filter(text__startswith="sweeftuig").exists())
        self.assertEqual(self.synset_a.status, Synset.Status.STUB)
        # Queries:
        # LOGIN_QUERIES
        # fetch synset (with wordnet, pos)
        # open assignments of the synset, with their users (the lock)
        # get_or_create word check (SELECT)
        # SAVEPOINT
        # INSERT word
        # INSERT word history
        # RELEASE SAVEPOINT
        # get_or_create sense check (SELECT)
        # SAVEPOINT
        # INSERT sense
        # INSERT sense history
        # fetch senses ordered by text (display_name recalculation)
        # UPDATE synset (display_name save)
        # RELEASE SAVEPOINT
        # UPDATE synset (status → draft)
        # INSERT synset history
        # fetch senses with words (context)
        # fetch sense examples (context)
        with self.assertNumQueries(LOGIN_QUERIES + 18):
            response = self.client.post(
                self._get_add_sense_url(self.synset_a),
                {"word_text": " sweeftuig   vis "},
            )
        self.assertEqual(response.status_code, 200)
        # The text is cleaned up, and language and POS come from the synset
        word = Word.objects.get(text="sweeftuig vis")
        self.assertEqual(word.language, self.wordnet.language)
        self.assertEqual(word.pos, self.pos_noun)
        self.assertTrue(Sense.objects.filter(word=word, synset=self.synset_a).exists())
        self.assertEqual(self._oob_heading(response), "sweeftuig vis")
        self.assertEqual(self._oob_status(response), Synset.Status.DRAFT)

    def test_add_sense_htmx_new_word_keeps_case_variant_separate(self):
        self._new_word("iSonto")
        # Queries: as in test_add_sense_htmx_new_word
        with self.assertNumQueries(LOGIN_QUERIES + 18):
            self.client.post(
                self._get_add_sense_url(self.synset_a), {"word_text": "isonto"}
            )
        self.assertEqual(self.synset_a.sense_set.get().word.text, "isonto")

    def test_add_sense_htmx_text_of_existing_word_reuses_it(self):
        # E.g. someone else created the word after this user's search
        self.assertFalse(self.synset_a.sense_set.exists())
        # Queries: as in test_add_sense_htmx_success, which also fetches the word first
        with self.assertNumQueries(LOGIN_QUERIES + 14):
            self.client.post(
                self._get_add_sense_url(self.synset_a),
                {"word_text": "toets woord"},
            )
        self.assertEqual(self.synset_a.sense_set.get().word, self.word_1)

    def test_add_sense_htmx_rejects_invalid_text(self):
        words_before = Word.objects.count()
        for text in ["   ", "x" * 101]:
            with self.subTest(text=text):
                # Queries:
                # LOGIN_QUERIES
                # fetch synset (with wordnet, pos)
                # open assignments of the synset, with their users (the lock)
                # fetch senses (context: none, so no examples query)
                with self.assertNumQueries(LOGIN_QUERIES + 3):
                    response = self.client.post(
                        self._get_add_sense_url(self.synset_a),
                        {"word_text": text},
                    )
                self.assertEqual(response.status_code, 200)
                self.assertIn("error", response.context)
                self.assertEqual(Word.objects.count(), words_before)
                self.assertFalse(self.synset_a.sense_set.exists())

    def test_add_sense_htmx_new_word_pos_not_allowed(self):
        # The search offers no "Create", but the view refuses a posted text too
        synset = self._synset_with_pos_not_allowed()
        words_before = Word.objects.count()
        # Queries:
        # LOGIN_QUERIES
        # fetch synset (with wordnet, pos)
        # open assignments of the synset, with their users (the lock)
        # fetch senses (context: none, so no examples query)
        with self.assertNumQueries(LOGIN_QUERIES + 3):
            response = self.client.post(
                self._get_add_sense_url(synset), {"word_text": "sweeftuig"}
            )
        self.assertContains(response, escape(_pos_not_allowed_error(synset)))
        self.assertEqual(Word.objects.count(), words_before)
        self.assertFalse(synset.sense_set.exists())

    def test_add_sense_htmx_text_of_longest_allowed_length(self):
        text = "x" * 100
        # Queries: as in test_add_sense_htmx_new_word
        with self.assertNumQueries(LOGIN_QUERIES + 18):
            self.client.post(
                self._get_add_sense_url(self.synset_a), {"word_text": text}
            )
        self.assertEqual(self.synset_a.sense_set.get().word.text, text)

    def _get_delete_sense_url(self, synset_obj, sense_obj):
        return reverse(
            "editor:delete_sense_htmx",
            kwargs={"synset_pk": synset_obj.pk, "sense_pk": sense_obj.pk},
        )

    def test_delete_sense_htmx_success(self):
        # sense_2 is synset_c's only word
        self.assertEqual(self.synset_c.display_name, "toets woord")
        self.assertEqual(self.synset_c.status, Synset.Status.STUB)
        # Queries:
        # LOGIN_QUERIES
        # fetch synset (with pos)
        # open assignments of the synset, with their users (the lock)
        # fetch sense
        # fetch sense examples (pre-delete PROTECT check)
        # DELETE sense
        # INSERT sense history
        # fetch senses with words (display_name recalculation)
        # UPDATE synset (display_name)
        # UPDATE synset (status → draft)
        # INSERT synset history
        # fetch senses with words (context)
        with self.assertNumQueries(LOGIN_QUERIES + 11):
            response = self.client.post(
                self._get_delete_sense_url(self.synset_c, self.sense_2)
            )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Sense.objects.filter(pk=self.sense_2.pk).exists())
        self.synset_c.refresh_from_db()
        self.assertEqual(self.synset_c.status, Synset.Status.DRAFT)
        self.assertEqual(self._oob_heading(response), "Synset (no words)")
        self.assertEqual(self._oob_status(response), Synset.Status.DRAFT)

    def test_delete_sense_htmx_wrong_synset(self):
        # sense_1 belongs to synset_b, not synset_a
        # Queries:
        # LOGIN_QUERIES
        # fetch synset (with pos)
        # open assignments of the synset, with their users (the lock)
        # fetch sense
        # fetch senses (context — synset_a has no senses so no examples query)
        with self.assertNumQueries(LOGIN_QUERIES + 4):
            response = self.client.post(
                self._get_delete_sense_url(self.synset_a, self.sense_1)
            )
        self.assertEqual(response.status_code, 200)
        self.assertIn("error", response.context)
        self.assertTrue(Sense.objects.filter(pk=self.sense_1.pk).exists())

    def test_delete_sense_htmx_invalid_synset(self):
        # Queries:
        # fetch synset (with pos; not found → 404)
        invalid_url = reverse(
            "editor:delete_sense_htmx",
            kwargs={"synset_pk": 99999, "sense_pk": self.sense_1.pk},
        )
        with self.assertNumQueries(LOGIN_QUERIES + 1):
            response = self.client.post(invalid_url)
        self.assertEqual(response.status_code, 404)

    def test_delete_sense_htmx_invalid_sense(self):
        # Queries:
        # fetch synset (with pos)
        # open assignments of the synset, with their users (the lock)
        # fetch sense (not found → 404)
        invalid_url = reverse(
            "editor:delete_sense_htmx",
            kwargs={"synset_pk": self.synset_b.pk, "sense_pk": 99999},
        )
        with self.assertNumQueries(LOGIN_QUERIES + 3):
            response = self.client.post(invalid_url)
        self.assertEqual(response.status_code, 404)

    def _get_add_sense_example_url(self, synset_obj):
        return reverse(
            "editor:add_sense_example_htmx", kwargs={"synset_pk": synset_obj.pk}
        )

    def _get_edit_sense_example_url(self, synset_obj, example_obj):
        return reverse(
            "editor:edit_sense_example_htmx",
            kwargs={"synset_pk": synset_obj.pk, "example_pk": example_obj.pk},
        )

    def _get_delete_sense_example_url(self, synset_obj, example_obj):
        return reverse(
            "editor:delete_sense_example_htmx",
            kwargs={"synset_pk": synset_obj.pk, "example_pk": example_obj.pk},
        )

    def _sense_example_texts(self, sense_obj):
        # Straight from the database, empty ones included, in creation order
        return list(
            SenseExample.objects.filter(sense=sense_obj)
            .order_by("pk")
            .values_list("text", flat=True)
        )

    def test_add_sense_example_htmx_success(self):
        self.assertEqual(self._sense_example_texts(self.sense_2), [])
        self.assertEqual(self.synset_c.status, Synset.Status.STUB)
        # Queries:
        # LOGIN_QUERIES
        # fetch sense (with word, synset), scoped to synset
        # open assignments of the synset, with their users (the lock)
        # INSERT example
        # INSERT example history
        # UPDATE synset (status → draft)
        # INSERT synset history
        # fetch non-empty examples (context)
        # fetch senses with words (heading)
        with self.assertNumQueries(LOGIN_QUERIES + 8):
            response = self.client.post(
                self._get_add_sense_example_url(self.synset_c),
                {"sense_pk": self.sense_2.pk, "text": "Nog 'n toets."},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._sense_example_texts(self.sense_2), ["Nog 'n toets."])
        # In <q>, so the browser adds the quotation marks and they aren't copied
        self.assertContains(
            response,
            '<q class="text-secondary fst-italic small">Nog \'n toets.</q>',
            html=True,
        )
        # The remove-word prompt in the re-rendered sense now counts the new example
        self.assertContains(
            response, "Its <strong>usage example</strong> will also be deleted."
        )
        # The new example is highlighted, and nothing else is
        new_example = SenseExample.objects.get(sense=self.sense_2)
        self.assertEqual(response.context["saved_pk"], new_example.pk)
        self.assertContains(response, "just-saved", count=1)
        self.synset_c.refresh_from_db()
        self.assertEqual(self.synset_c.status, Synset.Status.DRAFT)

    def test_add_sense_example_htmx_empty_text(self):
        self.assertEqual(self._sense_example_texts(self.sense_2), [])
        # Queries:
        # LOGIN_QUERIES
        # fetch sense (with word, synset), scoped to synset
        # open assignments of the synset, with their users (the lock)
        # fetch non-empty examples (context)
        # fetch senses with words (heading)
        with self.assertNumQueries(LOGIN_QUERIES + 4):
            response = self.client.post(
                self._get_add_sense_example_url(self.synset_c),
                {"sense_pk": self.sense_2.pk, "text": "   "},
            )
        self.assertEqual(response.status_code, 200)
        failed_form = response.context["sense"].failed_form
        self.assertTrue(failed_form.errors)
        # It's the add form, not an edit form
        self.assertIsNone(failed_form.instance.pk)
        self.assertContains(response, "is-invalid")
        self.assertEqual(self._sense_example_texts(self.sense_2), [])

    def test_add_sense_example_htmx_wrong_synset(self):
        # sense_2 belongs to synset_c, not synset_b
        self.assertNotEqual(self.sense_2.synset_id, self.synset_b.pk)
        self.assertEqual(self._sense_example_texts(self.sense_2), [])
        # Queries:
        # LOGIN_QUERIES
        # fetch sense scoped to synset (not found → 404)
        with self.assertNumQueries(LOGIN_QUERIES + 1):
            response = self.client.post(
                self._get_add_sense_example_url(self.synset_b),
                {"sense_pk": self.sense_2.pk, "text": "Nog 'n toets."},
            )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self._sense_example_texts(self.sense_2), [])

    def test_edit_sense_example_htmx_success(self):
        Synset.objects.filter(pk=self.synset_b.pk).update(status=Synset.Status.COMPLETE)
        self.synset_b.refresh_from_db()
        self.assertEqual(self.synset_b.status, Synset.Status.COMPLETE)
        self.assertEqual(self.sense_example.text, "Hierdie is 'n toets.")
        # Queries:
        # LOGIN_QUERIES
        # fetch example (with sense, word, synset), scoped to synset
        # open assignments of the synset, with their users (the lock)
        # UPDATE example
        # INSERT example history
        # UPDATE synset (status → draft)
        # INSERT synset history
        # fetch non-empty examples (context)
        # fetch senses with words (heading)
        with self.assertNumQueries(LOGIN_QUERIES + 8):
            response = self.client.post(
                self._get_edit_sense_example_url(self.synset_b, self.sense_example),
                {"text": "Hierdie is 'n beter toets."},
            )
        self.assertEqual(response.status_code, 200)
        self.sense_example.refresh_from_db()
        self.assertEqual(self.sense_example.text, "Hierdie is 'n beter toets.")
        # The edited example is highlighted, and nothing else is
        self.assertEqual(response.context["saved_pk"], self.sense_example.pk)
        self.assertContains(response, "just-saved", count=1)
        self.synset_b.refresh_from_db()
        self.assertEqual(self.synset_b.status, Synset.Status.DRAFT)

    def test_edit_sense_example_htmx_unchanged(self):
        Synset.objects.filter(pk=self.synset_b.pk).update(status=Synset.Status.REVIEWED)
        self.synset_b.refresh_from_db()
        self.assertEqual(self.synset_b.status, Synset.Status.REVIEWED)
        # Trailing whitespace is stripped by the form, so this counts as unchanged.
        self.assertEqual(self.sense_example.text, "Hierdie is 'n toets.")
        # Queries:
        # LOGIN_QUERIES
        # fetch example (with sense, word, synset), scoped to synset
        # open assignments of the synset, with their users (the lock)
        # fetch non-empty examples (context)
        # fetch senses with words (heading)
        with self.assertNumQueries(LOGIN_QUERIES + 4):
            response = self.client.post(
                self._get_edit_sense_example_url(self.synset_b, self.sense_example),
                {"text": "Hierdie is 'n toets.  "},
            )
        self.assertEqual(response.status_code, 200)
        self.sense_example.refresh_from_db()
        self.assertEqual(self.sense_example.text, "Hierdie is 'n toets.")
        # Nothing was saved, so nothing is highlighted
        self.assertNotContains(response, "just-saved")
        self.synset_b.refresh_from_db()
        self.assertEqual(self.synset_b.status, Synset.Status.REVIEWED)

    def test_edit_sense_example_htmx_empty_text(self):
        self.assertEqual(self.sense_example.text, "Hierdie is 'n toets.")
        # Queries:
        # LOGIN_QUERIES
        # fetch example (with sense, word, synset), scoped to synset
        # open assignments of the synset, with their users (the lock)
        # fetch non-empty examples (context)
        # fetch senses with words (heading)
        with self.assertNumQueries(LOGIN_QUERIES + 4):
            response = self.client.post(
                self._get_edit_sense_example_url(self.synset_b, self.sense_example),
                {"text": ""},
            )
        self.assertEqual(response.status_code, 200)
        failed_form = response.context["sense"].failed_form
        self.assertTrue(failed_form.errors)
        # It's this example's edit form
        self.assertEqual(failed_form.instance.pk, self.sense_example.pk)
        self.assertContains(response, "is-invalid")
        self.sense_example.refresh_from_db()
        self.assertEqual(self.sense_example.text, "Hierdie is 'n toets.")

    def test_edit_sense_example_htmx_wrong_synset(self):
        # sense_example belongs to synset_b (through sense_1), not synset_c
        self.assertNotEqual(self.sense_example.sense.synset_id, self.synset_c.pk)
        self.assertEqual(self.sense_example.text, "Hierdie is 'n toets.")
        # Queries:
        # LOGIN_QUERIES
        # fetch example scoped to synset (not found → 404)
        with self.assertNumQueries(LOGIN_QUERIES + 1):
            response = self.client.post(
                self._get_edit_sense_example_url(self.synset_c, self.sense_example),
                {"text": "Gekaap."},
            )
        self.assertEqual(response.status_code, 404)
        self.sense_example.refresh_from_db()
        self.assertEqual(self.sense_example.text, "Hierdie is 'n toets.")

    def test_delete_sense_example_htmx_success(self):
        Synset.objects.filter(pk=self.synset_b.pk).update(status=Synset.Status.COMPLETE)
        self.synset_b.refresh_from_db()
        self.assertEqual(self.synset_b.status, Synset.Status.COMPLETE)
        # The user has the synset, and could mark the work as done
        assignment = self._assign(self.synset_b, self.user)
        self.assertTrue(assignment.goal_reached())
        self.assertTrue(SenseExample.objects.filter(pk=self.sense_example.pk).exists())
        # Queries:
        # LOGIN_QUERIES
        # fetch example (with sense, word, synset), scoped to synset
        # open assignments of the synset, with their users (the lock)
        # DELETE example
        # INSERT example history
        # UPDATE synset (status → draft)
        # INSERT synset history
        # fetch non-empty examples (context)
        # fetch senses with words (heading)
        with self.assertNumQueries(LOGIN_QUERIES + 8):
            response = self.client.post(
                self._get_delete_sense_example_url(self.synset_b, self.sense_example)
            )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(SenseExample.objects.filter(pk=self.sense_example.pk).exists())
        self.synset_b.refresh_from_db()
        self.assertEqual(self.synset_b.status, Synset.Status.DRAFT)
        self.assertEqual(self._oob_status(response), Synset.Status.DRAFT)
        # Back to draft, so the user's assignment can't be marked as done any more
        step = str(self._oob_element(response, ".assignment-step"))
        self.assertNotIn("Mark as done", step)
        self.assertIn("To finish, set the status to", step)

    def test_delete_sense_example_htmx_wrong_synset(self):
        # sense_example belongs to synset_b (through sense_1), not synset_c
        self.assertNotEqual(self.sense_example.sense.synset_id, self.synset_c.pk)
        self.assertTrue(SenseExample.objects.filter(pk=self.sense_example.pk).exists())
        # Queries:
        # LOGIN_QUERIES
        # fetch example scoped to synset (not found → 404)
        with self.assertNumQueries(LOGIN_QUERIES + 1):
            response = self.client.post(
                self._get_delete_sense_example_url(self.synset_c, self.sense_example)
            )
        self.assertEqual(response.status_code, 404)
        self.assertTrue(SenseExample.objects.filter(pk=self.sense_example.pk).exists())

    def test_synset_detail_source_examples_readonly(self):
        # synset_e is copied from synset_d; give the source synset an example
        source_word = Word.objects.create(
            text="bron woord", pos=self.pos_verb, language=self.wordnet.language
        )
        source_sense = Sense.objects.create(word=source_word, synset=self.synset_d)
        source_example = SenseExample.objects.create(
            text="'n Bronvoorbeeld.", sense=source_sense
        )
        # Left over from the old tool; the source card must hide it, like the working card
        SenseExample.objects.create(text="", sense=source_sense)
        self.assertEqual(
            self._sense_example_texts(source_sense), ["'n Bronvoorbeeld.", ""]
        )
        self.assertEqual(self.synset_e.copied_from_id, self.synset_d.pk)
        # The assertions below rely on synset_e having no words of its own
        self.assertFalse(self.synset_e.sense_set.exists())
        # Queries:
        # LOGIN_QUERIES
        # SYNSET_DETAIL_QUERIES
        # relations of synset_d (source synset)
        # senses (with words) of synset_d
        # non-empty sense examples of synset_d
        # synset examples of synset_d
        with self.assertNumQueries(LOGIN_QUERIES + SYNSET_DETAIL_QUERIES + 4):
            response = self.client.get(self._get_synset_detail_url(self.synset_e))
        self.assertContains(response, "n Bronvoorbeeld.")
        (shown_sense,) = response.context["source_card"]["senses"]
        self.assertEqual(
            [example.text for example in shown_sense.senseexample_set.all()],
            ["'n Bronvoorbeeld."],
        )
        # synset_e itself has no words, so any edit control would be the source's
        self.assertNotContains(response, "Add usage example")
        self.assertNotContains(response, f"del-sense-example-{source_example.pk}")
        self.assertNotContains(
            response,
            reverse(
                "editor:edit_sense_example_htmx",
                kwargs={"synset_pk": self.synset_e.pk, "example_pk": source_example.pk},
            ),
        )

    def test_synset_detail_hides_empty_examples(self):
        SenseExample.objects.create(text="", sense=self.sense_1)
        self.assertEqual(
            self._sense_example_texts(self.sense_1), [self.sense_example.text, ""]
        )
        # Queries:
        # LOGIN_QUERIES
        # SYNSET_DETAIL_QUERIES
        # guess source synset by Princeton ID
        # non-empty sense examples
        with self.assertNumQueries(LOGIN_QUERIES + SYNSET_DETAIL_QUERIES + 2):
            response = self.client.get(self._get_synset_detail_url(self.synset_b))
        sense = response.context["senses"][0]
        self.assertEqual(
            [example.text for example in sense.senseexample_set.all()],
            [self.sense_example.text],
        )

    def test_synset_detail_examples_sorted_alphabetically(self):
        # Created out of order, so pk order and alphabetical order differ
        SenseExample.objects.create(text="Wortel.", sense=self.sense_1)
        SenseExample.objects.create(text="Appel.", sense=self.sense_1)
        self.assertEqual(
            self._sense_example_texts(self.sense_1),
            ["Hierdie is 'n toets.", "Wortel.", "Appel."],
        )
        # Queries:
        # LOGIN_QUERIES
        # SYNSET_DETAIL_QUERIES
        # guess source synset by Princeton ID
        # non-empty sense examples
        with self.assertNumQueries(LOGIN_QUERIES + SYNSET_DETAIL_QUERIES + 2):
            response = self.client.get(self._get_synset_detail_url(self.synset_b))
        sense = response.context["senses"][0]
        self.assertEqual(
            [example.text for example in sense.senseexample_set.all()],
            ["Appel.", "Hierdie is 'n toets.", "Wortel."],
        )

    def test_synset_detail_example_forms_from_form_fields(self):
        # sense_1 is synset_b's only sense, with one example: one edit form, one add
        self.assertEqual(list(self.synset_b.sense_set.all()), [self.sense_1])
        self.assertEqual(
            self._sense_example_texts(self.sense_1), ["Hierdie is 'n toets."]
        )
        max_length = SenseExample._meta.get_field("text").max_length
        # Queries (building the forms adds none):
        # LOGIN_QUERIES
        # SYNSET_DETAIL_QUERIES
        # guess source synset by Princeton ID
        # non-empty sense examples
        with self.assertNumQueries(LOGIN_QUERIES + SYNSET_DETAIL_QUERIES + 2):
            response = self.client.get(self._get_synset_detail_url(self.synset_b))
        self.assertContains(response, f'maxlength="{max_length}"', count=2)
        # A page load highlights nothing; only a save does
        self.assertNotContains(response, "just-saved")
        # The edit textarea is pre-filled with the saved text. Anchored to the
        # textarea's tags, because the same text also appears in the <q>.
        self.assertContains(response, ">Hierdie is &#x27;n toets.</textarea>")

    def test_synset_detail_delete_sense_warns_about_example(self):
        # sense_1 (synset_b) has one example
        self.assertEqual(
            self._sense_example_texts(self.sense_1), ["Hierdie is 'n toets."]
        )
        # Queries:
        # LOGIN_QUERIES
        # SYNSET_DETAIL_QUERIES
        # guess source synset by Princeton ID
        # non-empty sense examples
        with self.assertNumQueries(LOGIN_QUERIES + SYNSET_DETAIL_QUERIES + 2):
            response = self.client.get(self._get_synset_detail_url(self.synset_b))
        self.assertContains(
            response, "Its <strong>usage example</strong> will also be deleted."
        )

    def test_synset_detail_delete_sense_warns_about_examples(self):
        SenseExample.objects.create(text="'n Tweede toets.", sense=self.sense_1)
        self.assertEqual(len(self._sense_example_texts(self.sense_1)), 2)
        # Queries:
        # LOGIN_QUERIES
        # SYNSET_DETAIL_QUERIES
        # guess source synset by Princeton ID
        # non-empty sense examples
        with self.assertNumQueries(LOGIN_QUERIES + SYNSET_DETAIL_QUERIES + 2):
            response = self.client.get(self._get_synset_detail_url(self.synset_b))
        self.assertContains(
            response, "Its <strong>2 usage examples</strong> will also be deleted."
        )

    def test_synset_detail_delete_sense_no_warning_without_examples(self):
        # An empty example isn't shown, so it isn't warned about either
        SenseExample.objects.filter(pk=self.sense_example.pk).update(text="")
        # The example still exists; only its text is empty
        self.assertEqual(self._sense_example_texts(self.sense_1), [""])
        # Queries:
        # LOGIN_QUERIES
        # SYNSET_DETAIL_QUERIES
        # guess source synset by Princeton ID
        # non-empty sense examples
        with self.assertNumQueries(LOGIN_QUERIES + SYNSET_DETAIL_QUERIES + 2):
            response = self.client.get(self._get_synset_detail_url(self.synset_b))
        self.assertContains(response, "Remove this word from the synset?")
        self.assertNotContains(response, "will also be deleted")

    def test_status_htmx_empty_example_counts_as_missing(self):
        SenseExample.objects.filter(pk=self.sense_example.pk).update(text="")
        # The example still exists; only its text is empty
        self.assertEqual(self._sense_example_texts(self.sense_1), [""])
        # The status must stay draft, so it has to start as draft
        self.assertEqual(self.synset_b.status, Synset.Status.DRAFT)
        # Queries:
        # LOGIN_QUERIES
        # CONCERN_CHECKS
        # fetch synset
        # open assignments of the synset, with their users (the lock)
        # fetch senses
        # fetch non-empty examples
        # fetch words
        # check for relations
        with self.assertNumQueries(LOGIN_QUERIES + CONCERN_CHECKS + 6):
            response = self.client.post(
                self._get_synset_status_htmx_url(self.synset_b),
                {"new_status": Synset.Status.COMPLETE},
            )
        self.assertIn(
            '"toets woord" has no usage example.', response.context["warnings"]
        )
        self.synset_b.refresh_from_db()
        self.assertEqual(self.synset_b.status, Synset.Status.DRAFT)

    def _assign(self, synset, user, goal=Assignment.Goal.TO_COMPLETE, **kwargs):
        """Assign the synset to the user, as an open assignment."""
        return Assignment.objects.create(
            user=user,
            assigner=user,
            goal=goal,
            target_synset=synset,
            target_wordnet=synset.wordnet,
            **kwargs,
        )

    def test_synset_detail_locked_to_someone_else(self):
        thandi = User.objects.create_user(
            username="thandi", first_name="Thandi", last_name="Nkosi"
        )
        self._assign(self.synset_a, thandi, instructions="Voeg 'n definisie by.")
        # synset_a has no words, so the page has no sense examples to fetch
        self.assertFalse(self.synset_a.sense_set.exists())
        # Queries:
        # LOGIN_QUERIES
        # SYNSET_DETAIL_QUERIES
        with self.assertNumQueries(LOGIN_QUERIES + SYNSET_DETAIL_QUERIES):
            response = self.client.get(self._get_synset_detail_url(self.synset_a))
        self.assertTrue(response.context["readonly"])
        self.assertContains(response, "Synset assigned to Thandi Nkosi to complete")
        self.assertContains(response, "You can view it, but not edit it.")
        # The instructions are for Thandi only
        self.assertNotIn("Voeg 'n definisie by.", self._page_text(response))
        # The source card hides its link controls, as the other snippets do
        self.assertNotContains(
            response,
            reverse("editor:link_synset_form_htmx", kwargs={"pk": self.synset_a.pk}),
        )

    def test_synset_detail_locked_to_you(self):
        self._assign(
            self.synset_a,
            self.user,
            instructions="Voeg 'n definisie by.",
            due_date=date(2027, 1, 22),
        )
        self.assertNotEqual(self.synset_a.status, Synset.Status.COMPLETE)
        # Queries:
        # LOGIN_QUERIES
        # SYNSET_DETAIL_QUERIES
        with self.assertNumQueries(LOGIN_QUERIES + SYNSET_DETAIL_QUERIES):
            response = self.client.get(self._get_synset_detail_url(self.synset_a))
        self.assertFalse(response.context["readonly"])
        self.assertNotContains(response, "Synset assigned to")
        self.assertContains(
            response,
            reverse("editor:link_synset_form_htmx", kwargs={"pk": self.synset_a.pk}),
        )
        # Your assignment: its goal, due date, instructions, and what's still needed
        text = self._page_text(response)
        self.assertIn("To complete · Due Jan. 22, 2027", text)
        self.assertIn("Voeg 'n definisie by.", text)
        self.assertNotIn("No notes.", text)
        self.assertIn("To finish, set the status to Complete.", text)
        self.assertNotIn("Mark as done", text)

    def test_synset_detail_your_review_waits(self):
        # Already reviewed, so that only the wait keeps Mark as done away
        self.synset_a.status = Synset.Status.REVIEWED
        self.synset_a.save()
        thandi = User.objects.create_user(username="thandi")
        self._assign(self.synset_a, thandi)
        self._assign(
            self.synset_a,
            self.user,
            goal=Assignment.Goal.TO_REVIEW,
            instructions="Kyk na die definisie.",
        )
        # Queries:
        # LOGIN_QUERIES
        # SYNSET_DETAIL_QUERIES
        with self.assertNumQueries(LOGIN_QUERIES + SYNSET_DETAIL_QUERIES):
            response = self.client.get(self._get_synset_detail_url(self.synset_a))
        text = self._page_text(response)
        # Your assignment says who you're waiting for, instead of the separate notice
        self.assertIn("This synset is assigned to thandi to complete.", text)
        self.assertNotIn("Synset assigned to", text)
        self.assertIn("To review", text)
        self.assertIn("Kyk na die definisie.", text)
        self.assertNotIn("To finish", text)
        self.assertNotIn("Mark as done", text)

    def _page_text(self, response):
        """The response's text without its tags, on one line."""
        return " ".join(unescape(strip_tags(response.content.decode())).split())

    def _set_status(self, synset, status):
        """Set the status on the synset page, past any warnings."""
        # Queries:
        # LOGIN_QUERIES
        # fetch synset
        # open assignments of the synset, with their users (the lock)
        # update synset
        # insert history record
        with self.assertNumQueries(LOGIN_QUERIES + 4):
            return self.client.post(
                self._get_synset_status_htmx_url(synset),
                {"new_status": status, "force_save": "true"},
            )

    def _mark_as_done_form(self, step, assignment):
        """The URL and fields of the Mark as done form in the assignment's next step."""
        attributes = [dict(e.attributes) for e in self._html_elements(step)]
        url = reverse("editor:mark_assignment_done", kwargs={"pk": assignment.pk})
        self.assertIn(url, [a.get("action") for a in attributes])
        return url, {a["name"]: a["value"] for a in attributes if "name" in a}

    def test_refused_mark_as_done_stays_on_the_synset_page(self):
        self.synset_a.status = Synset.Status.COMPLETE
        self.synset_a.save()
        assignment = self._assign(self.synset_a, self.user)
        # Queries:
        # LOGIN_QUERIES
        # SYNSET_DETAIL_QUERIES
        with self.assertNumQueries(LOGIN_QUERIES + SYNSET_DETAIL_QUERIES):
            page = self.client.get(self._get_synset_detail_url(self.synset_a))
        # This assignment has no instructions
        self.assertIn("No notes.", self._page_text(page))
        step = self._element_with_class(page, "assignment-step")
        url, fields = self._mark_as_done_form(step, assignment)
        # Edited in another tab since, which set it back to draft
        Synset.objects.filter(pk=self.synset_a.pk).update(status=Synset.Status.DRAFT)

        # Queries:
        # LOGIN_QUERIES
        # fetch the assignment, with its synset
        with self.assertNumQueries(LOGIN_QUERIES + 1):
            response = self.client.post(url, fields)

        assignment.refresh_from_db()
        self.assertIsNone(assignment.done_at)
        self.assertRedirects(
            response,
            self._get_synset_detail_url(self.synset_a),
            fetch_redirect_response=False,
        )

    def test_reaching_the_goal_offers_mark_as_done(self):
        assignment = self._assign(self.synset_b, self.user)
        self.assertFalse(assignment.goal_reached())

        response = self._set_status(self.synset_b, Synset.Status.COMPLETE)

        step = self._oob_element(response, ".assignment-step")
        self.assertIn("Mark as done", str(step))
        url, fields = self._mark_as_done_form(step, assignment)
        # Submit the form as it was sent: it goes on to the Work list
        # Queries:
        # LOGIN_QUERIES
        # fetch the assignment, with its synset
        # open assignments of the synset, with their users (the lock)
        # update the assignment
        # insert history record
        with self.assertNumQueries(LOGIN_QUERIES + 4):
            response = self.client.post(url, fields)
        self.assertRedirects(
            response, reverse("editor:work_list"), fetch_redirect_response=False
        )

    def test_admin_user_isnt_offered_someone_elses_mark_as_done(self):
        thandi = User.objects.create_user(username="thandi")
        assignment = self._assign(self.synset_b, thandi)
        self.user.is_staff = True
        self.user.save()

        response = self._set_status(self.synset_b, Synset.Status.COMPLETE)

        # Thandi's goal is reached, but it's for Thandi to say the work is done
        assignment.refresh_from_db()
        self.assertTrue(assignment.goal_reached())
        self.assertNotContains(response, "Mark as done")

    def test_synset_detail_locked_admin_user_can_edit(self):
        thandi = User.objects.create_user(username="thandi")
        self._assign(self.synset_a, thandi, goal=Assignment.Goal.TO_REVIEW)
        self.user.is_staff = True
        self.user.save()
        # Queries:
        # LOGIN_QUERIES
        # SYNSET_DETAIL_QUERIES
        with self.assertNumQueries(LOGIN_QUERIES + SYNSET_DETAIL_QUERIES):
            response = self.client.get(self._get_synset_detail_url(self.synset_a))
        self.assertFalse(response.context["readonly"])
        # Without a full name, the username
        self.assertContains(response, "Synset assigned to thandi to review")
        self.assertContains(response, "As an admin user, you can still edit it.")


class WorkListTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="testuser")
        self.assigner = User.objects.create_user(username="assigner")
        self.client.force_login(self.user)

        language = Language.objects.create(iso_code="afr", name="Afrikaans")
        self.wordnet = Wordnet.objects.create(name="Toets Wordnet", language=language)
        self.wordnet_2 = Wordnet.objects.create(
            name="'n Ander Toets Wordnet", language=language
        )
        self.pos = PartOfSpeech.objects.create(name="noun")
        self.url = reverse("editor:work_list")

    def _synset(self, display_name, status=Synset.Status.DRAFT, wordnet=None):
        return Synset.objects.create(
            display_name=display_name,
            definition="'n Toets synset",
            wordnet=wordnet or self.wordnet,
            pos=self.pos,
            status=status,
        )

    def _assign(self, user=None, **kwargs):
        if "target_synset" in kwargs:
            kwargs.setdefault("target_wordnet", kwargs["target_synset"].wordnet)
        return Assignment.objects.create(
            user=user or self.user, assigner=self.assigner, **kwargs
        )

    def _set_dates(self, assignment, **dates):
        """Set dates that the model sets itself, e.g. created_at (auto_now_add)."""
        Assignment.objects.filter(pk=assignment.pk).update(**dates)

    def _days_ago(self, days):
        return timezone.now() - timedelta(days=days)

    def test_lists_only_own_open_work_soonest_due_first(self):
        # Each created before the one it is to come after, so that the order isn't
        # the order of creation
        due_later = self._assign(
            target_synset=self._synset("later"),
            due_date=timezone.localdate() + timedelta(days=5),
        )
        due_sooner = self._assign(
            target_synset=self._synset("gouer"),
            due_date=timezone.localdate() + timedelta(days=1),
        )
        # Without a due date: last, and among them the oldest first
        newer = self._assign(target_synset=self._synset("nuwer"))
        older = self._assign(target_synset=self._synset("ouer"))
        self._set_dates(newer, created_at=self._days_ago(1))
        self._set_dates(older, created_at=self._days_ago(2))
        other_user = User.objects.create_user(username="otheruser")
        self._assign(user=other_user, target_synset=self._synset("iemand anders s'n"))
        self._assign(target_synset=self._synset("klaar"), done_at=timezone.now())

        # Queries:
        # LOGIN_QUERIES
        # count the open assignments, for the pagination
        # fetch the page of open assignments, with their synsets and wordnets
        # open assignments of the page's synsets, with their users (the locks)
        # list the wordnets, for the filters
        with self.assertNumQueries(LOGIN_QUERIES + 4):
            response = self.client.get(self.url)

        self.assertQuerySetEqual(
            response.context["page_obj"].object_list,
            [due_sooner, due_later, older, newer],
        )
        # Filtering from this tab stays on it: no hidden field for the Done tab
        self.assertNotContains(response, 'name="tab"')
        # The shared layout's Reset is the same page, without the filters
        self.assertInHTML(
            f'<a href="{self.url}" class="btn btn-secondary">Reset</a>',
            response.content.decode(),
        )

    def test_copy_not_yet_created_shows_source(self):
        source = self._synset("bron", wordnet=self.wordnet_2)
        self._assign(source_synset=source, target_wordnet=self.wordnet)

        # Queries: as in test_lists_only_own_open_work_soonest_due_first, but without
        # the locks: there's no synset yet. The row's source synset and target
        # wordnet come with the assignment, not lazily.
        with self.assertNumQueries(LOGIN_QUERIES + 3):
            response = self.client.get(self.url)

        self.assertContains(response, f'href="{source.get_absolute_url()}"')
        self.assertContains(response, "To copy into Toets Wordnet")
        # The action, named with the source and the wordnet
        self.assertContains(
            response, escape(f"Create copy: {source} in Toets Wordnet"), count=1
        )

    def test_next_step(self):
        # One row per case. The rule itself is tested in AssignmentModelTest.
        draft = self._synset("konsep")
        self._assign(target_synset=draft)
        complete = self._synset("voltooi", status=Synset.Status.COMPLETE)
        self._assign(target_synset=complete)
        to_review = self._synset("na te gaan", status=Synset.Status.COMPLETE)
        self._assign(target_synset=to_review, goal=Assignment.Goal.TO_REVIEW)
        reviewed = self._synset("nagegaan", status=Synset.Status.REVIEWED)
        self._assign(target_synset=reviewed, goal=Assignment.Goal.TO_REVIEW)

        # Queries: as in test_lists_only_own_open_work_soonest_due_first. Checking the
        # goal for each row uses the synset fetched with the assignment.
        with self.assertNumQueries(LOGIN_QUERIES + 4):
            response = self.client.get(self.url)

        # One action per row, found by its label, which names the synset. Until the
        # goal is reached, the goal's action; once it is, Mark as done.
        cases = [
            (draft, "Complete synset", "Mark as done"),
            (to_review, "Review synset", "Mark as done"),
            (complete, "Mark as done", "Complete synset"),
            (reviewed, "Mark as done", "Review synset"),
        ]
        for synset, action, not_action in cases:
            with self.subTest(synset=synset.display_name):
                self.assertContains(response, escape(f"{action}: {synset}"), count=1)
                self.assertNotContains(response, escape(f"{not_action}: {synset}"))
        self.assertNotContains(response, "is still working on it.")

    def test_review_waits_for_completing(self):
        # Reviews assigned up front, while someone else completes the synset. The
        # status doesn't matter: the review waits until they mark their work done.
        synset = self._synset("konsep")
        thandi = User.objects.create_user(
            username="thandi", first_name="Thandi", last_name="Nkosi"
        )
        self._assign(user=thandi, target_synset=synset)
        self._assign(target_synset=synset, goal=Assignment.Goal.TO_REVIEW)
        complete = self._synset("voltooi", status=Synset.Status.COMPLETE)
        # Without a full name, the username
        sipho = User.objects.create_user(username="sipho")
        self._assign(user=sipho, target_synset=complete)
        self._assign(target_synset=complete, goal=Assignment.Goal.TO_REVIEW)
        # Another review, of a synset nobody is completing: it's this user's turn
        not_waiting = self._synset("na te gaan", status=Synset.Status.COMPLETE)
        self._assign(target_synset=not_waiting, goal=Assignment.Goal.TO_REVIEW)

        # Queries: as in test_lists_only_own_open_work_soonest_due_first. Who a review
        # waits for comes from the locks, fetched for the whole page at once.
        with self.assertNumQueries(LOGIN_QUERIES + 4):
            response = self.client.get(self.url)

        self.assertContains(response, "Thandi Nkosi is still working on it.", count=1)
        self.assertContains(response, "sipho is still working on it.", count=1)
        # Nothing to do on a waiting review: only the review that isn't waiting
        # offers its action
        self.assertNotContains(response, escape(f"Review synset: {synset}"))
        self.assertNotContains(response, escape(f"Review synset: {complete}"))
        self.assertContains(response, escape(f"Review synset: {not_waiting}"), count=1)

    def test_review_stops_waiting_once_completing_is_done(self):
        synset = self._synset("voltooi", status=Synset.Status.COMPLETE)
        completer = User.objects.create_user(username="completer")
        self._assign(user=completer, target_synset=synset, done_at=timezone.now())
        self._assign(target_synset=synset, goal=Assignment.Goal.TO_REVIEW)

        # Queries: as in test_lists_only_own_open_work_soonest_due_first
        with self.assertNumQueries(LOGIN_QUERIES + 4):
            response = self.client.get(self.url)

        self.assertNotContains(response, "is still working on it.")
        self.assertContains(response, escape(f"Review synset: {synset}"), count=1)

    def test_done_tab_lists_done_work_most_recent_first(self):
        earlier = self._assign(target_synset=self._synset("vroeër klaar"))
        recent = self._assign(target_synset=self._synset("onlangs klaar"))
        self._set_dates(earlier, done_at=self._days_ago(2))
        self._set_dates(recent, done_at=self._days_ago(1))
        self._assign(target_synset=self._synset("oop"))

        # Queries: as in test_lists_only_own_open_work_soonest_due_first, for done work
        with self.assertNumQueries(LOGIN_QUERIES + 3):
            response = self.client.get(self.url, {"tab": "done"})

        self.assertQuerySetEqual(
            response.context["page_obj"].object_list, [recent, earlier]
        )
        # Filtering from this tab stays on it
        self.assertInHTML(
            '<input type="hidden" name="tab" value="done">', response.content.decode()
        )

    def test_filters(self):
        wanted = self._assign(
            target_synset=self._synset("gesoek"), goal=Assignment.Goal.TO_REVIEW
        )
        # A copy not yet created is found by the wordnet it's to be copied into
        copy = self._assign(
            source_synset=self._synset("bron", wordnet=self.wordnet_2),
            target_wordnet=self.wordnet,
            goal=Assignment.Goal.TO_REVIEW,
        )
        # Another goal
        self._assign(target_synset=self._synset("voltooi"))
        # Another wordnet
        self._assign(
            target_synset=self._synset("ander", wordnet=self.wordnet_2),
            goal=Assignment.Goal.TO_REVIEW,
        )
        filters = {"wordnet": [str(self.wordnet.pk)], "goal": ["review"]}

        # Queries:
        # LOGIN_QUERIES
        # fetch the ticked wordnet, to check it's a choice
        # then as in test_lists_only_own_open_work_soonest_due_first
        with self.assertNumQueries(LOGIN_QUERIES + 5):
            response = self.client.get(self.url, {**filters, "page": "1"})

        self.assertQuerySetEqual(
            response.context["page_obj"].object_list, [wanted, copy]
        )
        # Both tabs keep the filters, and start from the first page
        self.assertEqual(
            parse_qs(urlsplit(response.context["todo_url"]).query), filters
        )
        self.assertEqual(
            parse_qs(urlsplit(response.context["done_url"]).query),
            {**filters, "tab": ["done"]},
        )


class MarkAssignmentDoneTest(TestCase):
    """Mark as done, as the Work list sends it."""

    def setUp(self):
        self.user = User.objects.create_user(username="testuser")
        self.client.force_login(self.user)
        self.other_user = User.objects.create_user(
            username="thandi", first_name="Thandi", last_name="Nkosi"
        )
        language = Language.objects.create(iso_code="afr", name="Afrikaans")
        self.wordnet = Wordnet.objects.create(name="Toets Wordnet", language=language)
        self.synset = Synset.objects.create(
            display_name="voltooi",
            definition="'n Toets synset",
            wordnet=self.wordnet,
            pos=PartOfSpeech.objects.create(name="noun"),
            status=Synset.Status.COMPLETE,
        )
        # The Work list's own URL, as the form sends it: back to the same tab,
        # page and filters
        self.next = reverse("editor:work_list") + "?goal=complete&page=2"

    def _assign(self, user=None, **kwargs):
        return Assignment.objects.create(
            user=user or self.user,
            assigner=self.user,
            target_synset=self.synset,
            target_wordnet=self.wordnet,
            **kwargs,
        )

    def _post(self, assignment, next_url=None):
        return self.client.post(
            reverse("editor:mark_assignment_done", kwargs={"pk": assignment.pk}),
            {"next": next_url or self.next},
        )

    def _messages(self, response):
        return [str(message) for message in get_messages(response.wsgi_request)]

    def test_mark_as_done(self):
        assignment = self._assign()
        self.assertIsNone(assignment.done_at)

        # Queries:
        # LOGIN_QUERIES
        # fetch the assignment, with its synset
        # open assignments of the synset, with their users (the lock)
        # update the assignment
        # insert history record
        with self.assertNumQueries(LOGIN_QUERIES + 4):
            response = self._post(assignment)

        self.assertRedirects(response, self.next, fetch_redirect_response=False)
        assignment.refresh_from_db()
        self.assertIsNotNone(assignment.done_at)
        self.assertEqual(
            self._messages(response),
            [f"Assignment marked as done. “{self.synset}” has moved to your Done tab."],
        )

    def _check_refused_until_goal_reached(self, goal, goal_status):
        # E.g. a page left open while the synset was edited, which set it to draft
        Synset.objects.filter(pk=self.synset.pk).update(status=Synset.Status.DRAFT)
        self.synset.refresh_from_db()
        self.assertEqual(self.synset.status, Synset.Status.DRAFT)
        assignment = self._assign(goal=goal)

        # Queries:
        # LOGIN_QUERIES
        # fetch the assignment, with its synset
        with self.assertNumQueries(LOGIN_QUERIES + 1):
            response = self._post(assignment)

        assignment.refresh_from_db()
        self.assertIsNone(assignment.done_at)
        # The text only: the statuses are badges, whose look may change. The
        # message is HTML, so the synset's name in it is escaped
        [message] = self._messages(response)
        self.assertEqual(
            strip_tags(message),
            f"Assignment not marked as done. The synset {escape(self.synset)} is Draft. "
            f"Set it to {goal_status} before marking the assignment as done.",
        )

    def test_refused_until_complete(self):
        self._check_refused_until_goal_reached(Assignment.Goal.TO_COMPLETE, "Complete")

    def test_refused_until_reviewed(self):
        self._check_refused_until_goal_reached(Assignment.Goal.TO_REVIEW, "Reviewed")

    def test_goal_not_reached_message_escapes_synset(self):
        # The message is marked safe, for its badges, so what users typed in the
        # synset must be escaped in it
        self.synset.definition = '<script>alert("XSS")</script>'
        assignment = self._assign()

        message = _goal_not_reached_message(assignment)

        self.assertIn("&lt;script&gt;alert(&quot;XSS&quot;)&lt;/script&gt;", message)
        self.assertNotIn("<script>", message)

    def test_refused_while_review_waits(self):
        # The synset is reviewed, but the completer hasn't marked their work done
        Synset.objects.filter(pk=self.synset.pk).update(status=Synset.Status.REVIEWED)
        self.synset.refresh_from_db()
        self.assertEqual(self.synset.status, Synset.Status.REVIEWED)
        self._assign(user=self.other_user)
        review = self._assign(goal=Assignment.Goal.TO_REVIEW)

        # Queries:
        # LOGIN_QUERIES
        # fetch the assignment, with its synset
        # open assignments of the synset, with their users (the lock)
        with self.assertNumQueries(LOGIN_QUERIES + 2):
            response = self._post(review)

        review.refresh_from_db()
        self.assertIsNone(review.done_at)
        self.assertEqual(
            self._messages(response),
            [
                (
                    "Assignment not marked as done. "
                    f"Thandi Nkosi is still working on “{self.synset}”."
                )
            ],
        )

    def test_refused_when_not_own_open_assignment(self):
        # Someone else's, or reassigned since the page was loaded
        assignment = self._assign(user=self.other_user)

        # Queries:
        # LOGIN_QUERIES
        # fetch the assignment (not found)
        with self.assertNumQueries(LOGIN_QUERIES + 1):
            response = self._post(assignment)

        self.assertRedirects(response, self.next, fetch_redirect_response=False)
        assignment.refresh_from_db()
        self.assertIsNone(assignment.done_at)
        self.assertEqual(
            self._messages(response),
            ["Assignment not marked as done. It’s no longer open on your Work list."],
        )

    def test_next_on_another_site_goes_to_work_list(self):
        assignment = self._assign()

        # Queries: as in test_mark_as_done
        with self.assertNumQueries(LOGIN_QUERIES + 4):
            response = self._post(assignment, "https://example.com/")

        self.assertRedirects(
            response, reverse("editor:work_list"), fetch_redirect_response=False
        )


class AssignmentModelTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="testuser")
        self.other_user = User.objects.create_user(username="otheruser")
        self.assigner = User.objects.create_user(username="assigner")
        language = Language.objects.create(iso_code="eng", name="English")
        pos = PartOfSpeech.objects.create(name="noun")
        self.wordnet = Wordnet.objects.create(name="Test Wordnet", language=language)
        self.wordnet_2 = Wordnet.objects.create(
            name="Test Wordnet 2", language=language
        )
        self.synset_a = Synset.objects.create(
            definition="A test synset", wordnet=self.wordnet, pos=pos
        )
        self.synset_b = Synset.objects.create(
            definition="Another test synset", wordnet=self.wordnet, pos=pos
        )

    def test_goal_reached(self):
        synset = self.synset_a
        to_complete = Assignment(
            user=self.user, assigner=self.assigner, target_synset=synset
        )
        to_review = Assignment(
            user=self.user,
            assigner=self.assigner,
            target_synset=synset,
            goal=Assignment.Goal.TO_REVIEW,
        )
        # (status, reached for "to complete", reached for "to review")
        cases = [
            (Synset.Status.STUB, False, False),
            (Synset.Status.DRAFT, False, False),
            (Synset.Status.COMPLETE, True, False),
            # Set to reviewed without a review: not what "to complete" asked for
            (Synset.Status.REVIEWED, False, True),
        ]
        for status, complete_reached, review_reached in cases:
            with self.subTest(status=status):
                synset.status = status
                self.assertIs(to_complete.goal_reached(), complete_reached)
                self.assertIs(to_review.goal_reached(), review_reached)

    def test_copy_not_yet_created_reaches_no_goal(self):
        copy = Assignment(
            user=self.user,
            assigner=self.assigner,
            source_synset=self.synset_a,
            target_wordnet=self.wordnet_2,
        )
        self.assertIs(copy.goal_reached(), False)

    def test_clean_on_assignment(self):
        no_target_synset = Assignment(
            user=self.user,
            assigner=self.assigner,
            source_synset=self.synset_a,
            target_wordnet=self.wordnet,
        )
        no_target_synset.full_clean()  # Valid: doesn't raise.

        no_target_wordnet = Assignment(
            user=self.user,
            assigner=self.assigner,
            source_synset=self.synset_a,
            target_synset=self.synset_b,
        )
        no_target_wordnet.full_clean()
        self.assertEqual(no_target_wordnet.target_wordnet, self.wordnet)

        no_synset = Assignment(
            user=self.user, assigner=self.assigner, target_wordnet=self.wordnet
        )
        with self.assertRaisesMessage(
            ValidationError,
            "Choose a source synset to copy, or an existing target synset.",
        ):
            no_synset.full_clean()

        no_target_synset_or_wordnet = Assignment(
            user=self.user, assigner=self.assigner, source_synset=self.synset_a
        )
        with self.assertRaisesMessage(
            ValidationError, "Specify either a target wordnet or target synset."
        ):
            no_target_synset_or_wordnet.full_clean()

        incompatible_wordnet_and_synset = Assignment(
            user=self.user,
            assigner=self.assigner,
            source_synset=self.synset_a,
            target_synset=self.synset_b,
            target_wordnet=self.wordnet_2,
        )
        with self.assertRaisesMessage(
            ValidationError, "Target synset must belong to target wordnet."
        ):
            incompatible_wordnet_and_synset.full_clean()

    def test_one_assignment_per_user_per_synset(self):
        Assignment.objects.create(
            user=self.user,
            assigner=self.assigner,
            source_synset=self.synset_a,
            target_wordnet=self.wordnet_2,
        )
        Assignment.objects.create(
            user=self.user,
            assigner=self.assigner,
            target_synset=self.synset_b,
            target_wordnet=self.wordnet,
        )

        # A review of work the same person was asked to complete.
        same_source = Assignment(
            user=self.user,
            assigner=self.assigner,
            goal=Assignment.Goal.TO_REVIEW,
            source_synset=self.synset_a,
            target_wordnet=self.wordnet_2,
        )
        with self.assertRaisesMessage(
            ValidationError,
            "This person already has an assignment to copy this synset "
            "into this wordnet.",
        ):
            same_source.full_clean()

        same_target = Assignment(
            user=self.user,
            assigner=self.assigner,
            goal=Assignment.Goal.TO_REVIEW,
            target_synset=self.synset_b,
        )
        with self.assertRaisesMessage(
            ValidationError, "This person already has an assignment on this synset."
        ):
            same_target.full_clean()

        # The same source, copied into another wordnet, is other work.
        Assignment(
            user=self.user,
            assigner=self.assigner,
            source_synset=self.synset_a,
            target_wordnet=self.wordnet,
        ).full_clean()  # Valid: doesn't raise.

    def test_one_open_assignment_per_goal(self):
        Assignment.objects.create(
            user=self.user,
            assigner=self.assigner,
            source_synset=self.synset_a,
            target_wordnet=self.wordnet_2,
        )
        to_complete = Assignment.objects.create(
            user=self.user,
            assigner=self.assigner,
            target_synset=self.synset_b,
            target_wordnet=self.wordnet,
        )

        # Someone else, with the same goal
        same_source = Assignment(
            user=self.other_user,
            assigner=self.assigner,
            source_synset=self.synset_a,
            target_wordnet=self.wordnet_2,
        )
        with self.assertRaisesMessage(
            ValidationError,
            "There already is an open assignment with this goal to copy this "
            "synset into this wordnet.",
        ):
            same_source.full_clean()
        same_target = Assignment(
            user=self.other_user,
            assigner=self.assigner,
            target_synset=self.synset_b,
        )
        with self.assertRaisesMessage(
            ValidationError,
            "This synset already has an open assignment with this goal.",
        ):
            same_target.full_clean()

        # A review can be assigned up front, to someone else
        for review in [
            Assignment(
                user=self.other_user,
                assigner=self.assigner,
                goal=Assignment.Goal.TO_REVIEW,
                source_synset=self.synset_a,
                target_wordnet=self.wordnet_2,
            ),
            Assignment(
                user=self.other_user,
                assigner=self.assigner,
                goal=Assignment.Goal.TO_REVIEW,
                target_synset=self.synset_b,
            ),
        ]:
            review.full_clean()  # Valid: doesn't raise.

        # Once the work is done, the same goal can be assigned again
        to_complete.done_at = timezone.now()
        to_complete.save()
        same_target.full_clean()  # Valid: doesn't raise.


class AssignmentAdminTest(TestCase):
    def setUp(self):
        self.marissa = User.objects.create_superuser(username="marissa")
        self.linguist = User.objects.create_user(username="linguist")
        language = Language.objects.create(iso_code="zul", name="isiZulu")
        pos = PartOfSpeech.objects.create(name="noun")
        self.wordnet = Wordnet.objects.create(name="isiZulu", language=language)
        self.synset = Synset.objects.create(
            definition="A test synset", wordnet=self.wordnet, pos=pos
        )
        self.client.force_login(self.marissa)

    def _form_data(self, **kwargs):
        """Return the admin form's POST data for an assignment on self.synset."""
        return {
            "user": self.linguist.pk,
            "goal": Assignment.Goal.TO_COMPLETE,
            "source_synset": "",
            "target_synset": self.synset.pk,
            "target_wordnet": "",
            "done_at_0": "",
            "done_at_1": "",
            **kwargs,
        }

    def test_add_records_who_added_it(self):
        self.assertFalse(Assignment.objects.exists())

        # No assertNumQueries: this is Django's admin view, not one of ours.
        response = self.client.post(
            reverse("admin:editor_assignment_add"),
            # A hand-made request can't name someone else as the assigner.
            self._form_data(assigner=self.linguist.pk),
        )

        self.assertRedirects(response, reverse("admin:editor_assignment_changelist"))
        assignment = Assignment.objects.get()
        self.assertEqual(assignment.assigner, self.marissa)

    def test_change_keeps_the_assigner(self):
        assignment = Assignment.objects.create(
            user=self.linguist,
            assigner=self.marissa,
            target_synset=self.synset,
            target_wordnet=self.wordnet,
        )
        other_admin = User.objects.create_superuser(username="otheradmin")
        self.client.force_login(other_admin)

        # No assertNumQueries: this is Django's admin view, not one of ours.
        response = self.client.post(
            reverse("admin:editor_assignment_change", args=[assignment.pk]),
            self._form_data(goal=Assignment.Goal.TO_REVIEW),
        )

        self.assertRedirects(response, reverse("admin:editor_assignment_changelist"))
        assignment.refresh_from_db()
        self.assertEqual(assignment.goal, Assignment.Goal.TO_REVIEW)
        self.assertEqual(assignment.assigner, self.marissa)

    def test_done_filter(self):
        done = Assignment.objects.create(
            user=self.linguist,
            assigner=self.marissa,
            target_synset=self.synset,
            target_wordnet=self.wordnet,
            done_at=timezone.now(),
        )
        not_done = Assignment.objects.create(
            user=self.marissa,
            assigner=self.marissa,
            target_synset=self.synset,
            target_wordnet=self.wordnet,
        )
        url = reverse("admin:editor_assignment_changelist")

        # No assertNumQueries: this is Django's admin view, not one of ours.
        for value, expected in [("yes", [done]), ("no", [not_done])]:
            with self.subTest(done=value):
                response = self.client.get(url, {"done": value})
                self.assertQuerySetEqual(response.context["cl"].queryset, expected)


class LockTest(TestCase):
    """The lock rule: whose turn it is on a synset, and who may edit it."""

    def setUp(self):
        self.completer = User.objects.create_user(username="completer")
        self.reviewer = User.objects.create_user(username="reviewer")
        language = Language.objects.create(iso_code="zul", name="isiZulu")
        pos = PartOfSpeech.objects.create(name="noun")
        self.wordnet = Wordnet.objects.create(name="isiZulu", language=language)
        self.synset = Synset.objects.create(
            definition="A test synset", wordnet=self.wordnet, pos=pos
        )

    def _assign(self, user, goal, done=False):
        return Assignment.objects.create(
            user=user,
            assigner=user,
            goal=goal,
            target_synset=self.synset,
            target_wordnet=self.wordnet,
            done_at=timezone.now() if done else None,
        )

    def test_not_assigned(self):
        # Queries:
        # open assignments of the synset, with their users
        with self.assertNumQueries(1):
            self.assertIsNone(_lock(self.synset))

    def test_completer_goes_first(self):
        to_complete = self._assign(self.completer, Assignment.Goal.TO_COMPLETE)
        self._assign(self.reviewer, Assignment.Goal.TO_REVIEW)
        # Queries:
        # open assignments of the synset, with their users
        with self.assertNumQueries(1):
            lock = _lock(self.synset)
            # The user came with the assignment
            self.assertEqual(lock.user, self.completer)
        self.assertEqual(lock, to_complete)

    def test_review_once_completing_is_done(self):
        self._assign(self.completer, Assignment.Goal.TO_COMPLETE, done=True)
        to_review = self._assign(self.reviewer, Assignment.Goal.TO_REVIEW)
        self.assertEqual(_lock(self.synset), to_review)

    def test_done_work_doesnt_lock(self):
        self._assign(self.completer, Assignment.Goal.TO_COMPLETE, done=True)
        self._assign(self.reviewer, Assignment.Goal.TO_REVIEW, done=True)
        self.assertIsNone(_lock(self.synset))

    def test_can_edit(self):
        lock = self._assign(self.completer, Assignment.Goal.TO_COMPLETE)
        admin_user = User.objects.create_user(username="admin", is_staff=True)
        cases = [
            (self.completer, None, True),
            (self.completer, lock, True),
            (self.reviewer, lock, False),
            (admin_user, lock, True),
        ]
        for user, lock_, expected in cases:
            with self.subTest(user=user.username, locked=lock_ is not None):
                self.assertIs(_can_edit(user, lock_), expected)


class LockedSynsetViewsTest(TestCase):
    """Every view that changes a synset refuses a synset locked to someone else."""

    def setUp(self):
        self.user = User.objects.create_user(username="testuser")
        self.client.force_login(self.user)
        self.holder = User.objects.create_user(username="holder")

        language = Language.objects.create(iso_code="zul", name="isiZulu")
        self.pos = PartOfSpeech.objects.create(name="noun")
        self.wordnet = Wordnet.objects.create(name="isiZulu", language=language)
        source_language = Language.objects.create(iso_code="eng", name="English")
        self.source_wordnet = Wordnet.objects.create(
            name="Princeton", language=source_language
        )
        self.enterContext(self.settings(SOURCE_WORDNET_ID=self.source_wordnet.pk))
        self.source_synset = Synset.objects.create(
            wordnet=self.source_wordnet, pos=self.pos
        )

        self.synset = Synset.objects.create(
            definition="A locked synset",
            wordnet=self.wordnet,
            pos=self.pos,
            status=Synset.Status.COMPLETE,
        )
        self.word = Word.objects.create(text="inja", pos=self.pos, language=language)
        self.sense = Sense.objects.create(word=self.word, synset=self.synset)
        self.sense_example = SenseExample.objects.create(
            text="Inja iyakhonkotha.", sense=self.sense
        )
        self.synset_example = SynsetExample.objects.create(
            text="An example", synset=self.synset
        )
        self.other_synset = Synset.objects.create(wordnet=self.wordnet, pos=self.pos)
        self.relation_type = RelationType.objects.create(name="hyper", allowed=True)
        self.relation = Relation.objects.create(
            synset_from=self.synset,
            synset_to=self.other_synset,
            type=self.relation_type,
        )
        Assignment.objects.create(
            user=self.holder,
            assigner=self.holder,
            goal=Assignment.Goal.TO_COMPLETE,
            target_synset=self.synset,
            target_wordnet=self.wordnet,
        )

    def _post_refused(self, url_name, data=None, **kwargs):
        """Post to the view, and check that it refuses before changing anything."""
        # Queries:
        # LOGIN_QUERIES
        # fetch the synset (or the sense or example, with its synset)
        # open assignments of the synset, with their users (the lock)
        with self.assertNumQueries(LOGIN_QUERIES + 2):
            response = self.client.post(reverse(url_name, kwargs=kwargs), data or {})
        self.assertEqual(response.status_code, 403)

    def _assert_synset_unchanged(self):
        """The synset still has its definition, status and source link."""
        self.synset.refresh_from_db()
        self.assertEqual(self.synset.definition, "A locked synset")
        self.assertEqual(self.synset.status, Synset.Status.COMPLETE)
        self.assertIsNone(self.synset.copied_from)

    def test_status(self):
        self._post_refused(
            "editor:synset_status_htmx",
            {"new_status": Synset.Status.DRAFT},
            pk=self.synset.pk,
        )
        self._assert_synset_unchanged()

    def test_definition(self):
        self._post_refused(
            "editor:synset_definition",
            {"definition": "Changed"},
            pk=self.synset.pk,
        )
        self._assert_synset_unchanged()

    def test_delete_synset(self):
        # Its words are linked, but this view doesn't check for them: the page does
        self._post_refused("editor:delete_synset", pk=self.synset.pk)
        self.assertTrue(Synset.objects.filter(pk=self.synset.pk).exists())

    def test_delete_synset_example(self):
        self._post_refused(
            "editor:delete_synset_example_htmx",
            synset_pk=self.synset.pk,
            pk=self.synset_example.pk,
        )
        self.assertTrue(
            SynsetExample.objects.filter(pk=self.synset_example.pk).exists()
        )

    def test_add_sense(self):
        self._post_refused(
            "editor:add_sense_htmx", {"word_text": "umbodlwana"}, pk=self.synset.pk
        )
        self.assertQuerySetEqual(
            self.synset.sense_set.all(), [self.sense], ordered=False
        )
        self.assertFalse(Word.objects.filter(text="umbodlwana").exists())
        self._assert_synset_unchanged()

    def test_delete_sense(self):
        self._post_refused(
            "editor:delete_sense_htmx",
            synset_pk=self.synset.pk,
            sense_pk=self.sense.pk,
        )
        self.assertTrue(Sense.objects.filter(pk=self.sense.pk).exists())
        self._assert_synset_unchanged()

    def test_add_sense_example(self):
        self._post_refused(
            "editor:add_sense_example_htmx",
            {"sense_pk": self.sense.pk, "text": "Inja iyagijima."},
            synset_pk=self.synset.pk,
        )
        self.assertQuerySetEqual(
            self.sense.senseexample_set.all(), [self.sense_example], ordered=False
        )
        self._assert_synset_unchanged()

    def test_edit_sense_example(self):
        self._post_refused(
            "editor:edit_sense_example_htmx",
            {"text": "Changed"},
            synset_pk=self.synset.pk,
            example_pk=self.sense_example.pk,
        )
        self.sense_example.refresh_from_db()
        self.assertEqual(self.sense_example.text, "Inja iyakhonkotha.")
        self._assert_synset_unchanged()

    def test_delete_sense_example(self):
        self._post_refused(
            "editor:delete_sense_example_htmx",
            synset_pk=self.synset.pk,
            example_pk=self.sense_example.pk,
        )
        self.assertTrue(SenseExample.objects.filter(pk=self.sense_example.pk).exists())
        self._assert_synset_unchanged()

    def test_add_relation(self):
        self._post_refused(
            "editor:add_relation_htmx",
            {
                "type": self.relation_type.pk,
                "direction": "incoming",
                "target_pk": self.other_synset.pk,
            },
            pk=self.synset.pk,
        )
        self.assertQuerySetEqual(Relation.objects.all(), [self.relation])
        self._assert_synset_unchanged()

    def test_delete_relation(self):
        self._post_refused(
            "editor:delete_relation_htmx",
            synset_pk=self.synset.pk,
            rel_pk=self.relation.pk,
        )
        self.assertTrue(Relation.objects.filter(pk=self.relation.pk).exists())
        self._assert_synset_unchanged()

    def test_link_source_synset(self):
        self.assertIsNone(self.synset.copied_from)
        self._post_refused(
            "editor:link_synset_htmx",
            {"target_pk": self.source_synset.pk},
            pk=self.synset.pk,
        )
        self._assert_synset_unchanged()

    def test_holder_can_edit(self):
        # The same request as test_definition, by the user who has the synset
        self.client.force_login(self.holder)
        # Queries:
        # LOGIN_QUERIES
        # fetch the synset (with related objects)
        # open assignments of the synset, with their users (the lock)
        # update the synset
        # insert history record
        with self.assertNumQueries(LOGIN_QUERIES + 4):
            response = self.client.post(
                reverse("editor:synset_definition", kwargs={"pk": self.synset.pk}),
                {"definition": "Changed"},
            )
        self.assertRedirects(
            response,
            reverse("editor:synset_detail", kwargs={"pk": self.synset.pk}),
            fetch_redirect_response=False,
        )
        self.synset.refresh_from_db()
        self.assertEqual(self.synset.definition, "Changed")


class PosCorrectionConcurrencyTest(TransactionTestCase):
    def test_waiting_correction_cannot_overwrite_resolved_pos(self):
        user = User.objects.create_user(username="pos-editor")
        language = Language.objects.create(iso_code="afr", name="Afrikaans")
        wordnet = Wordnet.objects.create(name="Working", language=language)
        unknown = PartOfSpeech.objects.create(name="unknown", allowed=False)
        noun = PartOfSpeech.objects.create(name="noun")
        verb = PartOfSpeech.objects.create(name="verb")
        synset = Synset.objects.create(wordnet=wordnet, pos=unknown)
        self.client.force_login(user)
        other = Client()
        other.force_login(user)
        url = reverse("editor:correct_synset_pos", args=[synset.pk])
        started = Event()

        def signal_read(execute, sql, params, many, context):
            if sql.startswith("SELECT") and 'FROM "lex_synset"' in sql:
                started.set()
            return execute(sql, params, many, context)

        def correct():
            try:
                with connection.execute_wrapper(signal_read):
                    return other.post(url, {"pos": verb.pk})
            finally:
                connection.close()

        with (
            self.settings(SOURCE_WORDNET_ID=0),
            ThreadPoolExecutor(max_workers=1) as pool,
        ):
            with transaction.atomic():
                Synset.objects.select_for_update().get(pk=synset.pk)
                pending = pool.submit(correct)
                self.assertTrue(started.wait(timeout=5))
                with self.assertRaises(TimeoutError):
                    pending.result(timeout=0.1)
                self.assertEqual(
                    self.client.post(url, {"pos": noun.pk}).status_code,
                    302,
                )
            response = pending.result(timeout=10)
            self.assertRedirects(response, synset.get_absolute_url())
            self.assertEqual(
                list(get_messages(response.wsgi_request)),
                [
                    Message(
                        message_constants.WARNING,
                        "The part of speech has already been changed to “noun” "
                        "and cannot be edited again.",
                    )
                ],
            )
        synset.refresh_from_db()
        self.assertEqual(synset.pos_id, noun.pk)
        self.assertEqual(synset.history.count(), 2)
