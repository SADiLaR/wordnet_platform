from urllib.parse import urlsplit, urlunsplit

from django.contrib import messages
from django.contrib.auth.middleware import LoginRequiredMiddleware
from django.contrib.auth.views import redirect_to_login
from django.shortcuts import resolve_url
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _
from django_htmx.http import HttpResponseClientRedirect


class HtmxLoginRequiredMiddleware(LoginRequiredMiddleware):
    """Require login for every view not marked `@login_not_required`, also with HTMX.

    Django's middleware redirects to the login page. An HTMX request would follow
    that redirect and swap the whole login page into part of the page, e.g. the word
    list. Instead, HTMX requests get an `HX-Redirect` header, which makes HTMX load
    the login page as a full page.

    After login, the user should return to the page they were on (HX-Current-URL),
    not to the URL of the HTMX request: that is often a POST-only view.

    Normal POSTs return to a safe local Referer URL, with a warning that
    the submission wasn't saved. No submitted return URL or POST body is replayed.
    """

    def handle_no_permission(self, request, view_func):
        if not request.htmx:
            if request.method == "POST":
                next_url = reverse("editor:front_page")
                referer = request.headers.get("Referer")
                if url_has_allowed_host_and_scheme(
                    referer,
                    allowed_hosts={request.get_host()},
                    require_https=request.is_secure(),
                ):
                    parts = urlsplit(referer.strip())
                    next_url = urlunsplit(
                        (
                            "",
                            "",
                            "/" + parts.path.lstrip("/"),
                            parts.query,
                            parts.fragment,
                        )
                    )
                messages.warning(
                    request,
                    _("Your submission was not saved. Please log in and try again."),
                )
                return redirect_to_login(
                    next_url,
                    resolve_url(self.get_login_url(view_func)),
                    self.get_redirect_field_name(view_func),
                )
            return super().handle_no_permission(request, view_func)

        login_url = resolve_url(self.get_login_url(view_func))
        # None if the header is missing or names another site, so we can't be
        # used to send someone to another site after login
        next_url = request.htmx.current_url_abs_path
        if next_url:
            redirect_field_name = self.get_redirect_field_name(view_func)
            login_url = redirect_to_login(next_url, login_url, redirect_field_name).url
        return HttpResponseClientRedirect(login_url)
