# halopy/ui.py guards its nicegui import, so resolve_list_params() is importable
# and testable even in an environment where the `ui` extra isn't installed.
from halopy.ui import DEFAULT_LIST_PARAMS, resolve_list_params


def test_empty_params_get_safe_defaults():
    assert resolve_list_params({}) == DEFAULT_LIST_PARAMS


def test_explicit_page_no_overrides_the_default():
    # e.g. a user-added filter chip for a specific page
    result = resolve_list_params({"page_no": 7})
    assert result["page_no"] == 7
    assert result["pageinate"] is True  # other defaults still apply


def test_unrelated_filter_passes_through_untouched():
    result = resolve_list_params({"assetgroup_id": 101})
    assert result["assetgroup_id"] == 101
    assert result["page_no"] == 1
