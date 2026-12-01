import html
import re

from django import template
from django.utils.safestring import mark_safe

from editor.forms import SenseExampleForm
from editor.views import _pos_not_allowed_error

register = template.Library()


def html_escape(s):
    return html.escape(s)


@register.filter()
def highlight(text, q):
    if not text or not q:
        return text
    text = str(text or "")
    q = html_escape(q)
    q_re = re.compile(f"({re.escape(q)})", re.IGNORECASE)
    text = html_escape(text)
    return mark_safe(q_re.sub(r"<strong>\1</strong>", text))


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
