"""Shared test setup. Run: pytest"""

import pytest

from bot import views_common


@pytest.fixture(autouse=True)
def _forget_post_kinds():
    """The bot remembers which event posts are older cards, by message id.
    Tests reuse the same few ids, so each starts with nothing remembered."""
    views_common._POST_IS_CARD.clear()
    yield
    views_common._POST_IS_CARD.clear()
