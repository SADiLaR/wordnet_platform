import html
import re
from itertools import batched

from django import template
from django.utils.safestring import mark_safe

from editor.forms import SenseExampleForm
from editor.views import _pos_not_allowed_error, _status_badge_in_text

register = template.Library()


def html_escape(s):
    return html.escape(s)


@register.filter()
def highlight(text, q):
    if not text or not q:
        return text
    text = str(text or "")

    q_re = re.compile(f"({re.escape(q)})", re.IGNORECASE)
    parts = []
    for pair in batched(q_re.split(text), n=2):
        # re.split() always return an odd number of matches. They are pairs of
        # non-match, match, ending in the remaning non-matching part. A part
        # can be empty, e.g. for a match at the start or end of the string.
        if len(pair) == 2:
            non_matching, matching = pair
            parts.append(html_escape(non_matching))
            parts.append(f"<strong>{html_escape(matching)}</strong>")
        else:
            # last one is always non-matching:
            parts.append(html_escape(pair[0]))
    return mark_safe("".join(parts))


# The texts of the senses' words, e.g. for joining with the join filter. Templates
# can't take an attribute from each item of a list, and Sense.__str__ is empty.
# `senses` must have their words loaded (select_related).
@register.filter()
def word_texts(senses):
    return [sense.word.text for sense in senses]


# Why no words can be added to the synset: its POS isn't allowed. The views give the
# same error, from the same function, so the page and the views can't disagree.
# `synset` must have its POS loaded (select_related).
@register.filter()
def pos_not_allowed_error(synset):
    return _pos_not_allowed_error(synset)


# A `Synset.Status` as a badge, for use inside a translated sentence, where {% include %}
# isn't allowed. The views' messages use the same function.
@register.filter()
def status_badge_in_text(status):
    return _status_badge_in_text(status)


# The sense example form: for editing `example`, or for adding one to the sense when
# there's no `example`. Building it here, when a template needs one, keeps the senses
# querysets lazy in views that don't render them. A view re-rendering a form that
# failed validation attaches it to the sense, and it replaces the form it came from:
# an edit form's instance is its example, an add form's is unsaved, with no pk.
@register.filter()
def example_form(sense, example=None):
    failed_form = getattr(sense, "failed_form", None)
    pk = example.pk if example is not None else None
    if failed_form is not None and failed_form.instance.pk == pk:
        return failed_form
    return SenseExampleForm(instance=example)
