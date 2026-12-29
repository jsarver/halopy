"""Halo Toolkit: a small local web UI on top of halopy."""
import argparse
import json
import sys
from itertools import batched  # Python 3.12+

try:
    from nicegui import run, ui
except ImportError as _nicegui_import_error:
    run = ui = None
else:
    _nicegui_import_error = None

from halopy.api.core import list_record
from halopy.client import HaloClient
from halopy.resources import RESOURCES

BATCH_SIZE = 50
READ_ONLY = {"id"}  # fields you never want to edit
# Spell these exactly as they appear in paths.py (your request() matches on k.lower())
FULL_DETAIL_FLAGS = {"includecustomfields", "includeassetfields", "showall"}
# What loads when the page opens
START_OBJECT = "Asset"
START_PARAMS = {"pageinate": True, "page_no": 10, "assetgroup_id": 101}
# Applied under whatever a caller passes to load(), so switching objects or
# clearing the last filter chip can't silently fall through to list_record's
# fetch-everything loop (see api/core.py) and blow through Halo's rate limit.
PAGE_SIZE = 50
DEFAULT_LIST_PARAMS = {"pageinate": True, "page_size": PAGE_SIZE, "page_no": 1}
# Columns that start hidden (still available in the Columns menu)
HIDE_BY_DEFAULT = {"changeguid", "colour"}


def resolve_list_params(params):
    """Fill in safe pagination defaults for whatever params a caller passes to load().

    A user-supplied value (including an explicit page_no from a filter chip) always wins.
    """
    return {**DEFAULT_LIST_PARAMS, **params}


# ---------------------------------------------------------------- theme

CSS = """
:root {
  --bg: #f6f7f7; --panel: #ffffff; --line: #e1e5e4; --text: #1c2624;
  --muted: #64716e; --hover: #f1f5f4; --picked: #e3f1ee;
}
body.body--dark {
  --bg: #121716; --panel: #1a201f; --line: #2d3634; --text: #e4eae8;
  --muted: #94a29e; --hover: #212927; --picked: #1d3833;
}
body, body.body--dark { background: var(--bg); color: var(--text);
  font-family: system-ui, "Segoe UI", sans-serif; }
.nicegui-content { padding: 12px 16px 16px; gap: 10px; }
.muted { color: var(--muted); }
body.body--dark .text-primary { --q-primary: #5cc4b5; }
body.body--dark .text-negative { --q-negative: #ff8a80; }
.bar { background: var(--panel) !important; color: var(--text) !important;
  border-bottom: 1px solid var(--line); }
.q-drawer { background: var(--panel) !important; border-color: var(--line) !important; }
.q-menu, .q-dialog .q-card { background: var(--panel) !important; color: var(--text);
  border: 1px solid var(--line); }
.q-dialog .q-card { border-radius: 12px; }
.q-btn { border-radius: 7px; font-weight: 500; }
.q-field--outlined .q-field__control { border-radius: 7px; }

.grid-table { background: var(--panel) !important; border: 1px solid var(--line);
  border-radius: 10px; color: var(--text); }
.grid-table .q-table__middle { max-height: calc(100vh - 192px); }
.grid-table thead th { position: sticky; top: 0; z-index: 1; background: var(--panel);
  color: var(--muted); font-size: 12px; font-weight: 600; }
.grid-table td { font-size: 13px; max-width: 320px; overflow: hidden; text-overflow: ellipsis; }
.grid-table td, .grid-table th { border-color: var(--line) !important; }
.grid-table tbody tr { cursor: pointer; }
.grid-table tbody tr:hover { background: var(--hover); }
.grid-table tbody tr.selected { background: var(--picked); }
.grid-table td::before, .grid-table td::after { display: none; }

.kv { display: grid; grid-template-columns: minmax(110px, 38%) 1fr; width: 100%; font-size: 13px; }
.kv > * { padding: 6px 10px 6px 0; border-bottom: 1px solid var(--line); overflow-wrap: anywhere; }
"""


def apply_theme():
    """Set component defaults once; every widget created later picks them up."""
    ui.button.default_props("unelevated no-caps")
    ui.input.default_props("outlined dense")
    ui.number.default_props("outlined dense")
    ui.select.default_props("outlined dense options-dense")
    ui.checkbox.default_props("dense")


# ---------------------------------------------------------------- helpers

def is_simple(value) -> bool:
    return not isinstance(value, (dict, list))


def noisy_fields(rows, fields):
    """Columns to hide at first: unset in every row, or an id whose name is also a column."""
    unset = (None, "", 0, -1)  # 0 also matches False
    return {
        f for f in fields
        if f in HIDE_BY_DEFAULT
        or (f.endswith("_id") and f"{f[:-3]}_name" in fields)
        or all(r.get(f) in unset for r in rows)
    } - {"id"}


def full_detail_params(resource):
    return {p: True for p in resource.GET.query_params if p in FULL_DETAIL_FLAGS}


def make_input(key, original):
    """Pick a widget that matches the type of the field's current value."""
    if isinstance(original, bool):
        return ui.checkbox(key, value=original)
    if isinstance(original, int):
        return ui.number(key, value=original, precision=0)
    if isinstance(original, float):
        return ui.number(key, value=original)
    return ui.input(key, value="" if original is None else str(original))


def read_value(widget, original):
    """Convert the widget value back to the original type so comparisons work."""
    v = widget.value
    if isinstance(original, int) and not isinstance(original, bool) and v is not None:
        return int(v)  # ui.number returns floats
    if original is None and v == "":
        return None
    return v


# ---------------------------------------------------------------- page

def build_page(client):
    ui.add_css(CSS)
    ui.colors(primary="#0f766e")

    state = {
        "resource": None, "name": None, "params": {},
        "fields": [], "noisy": set(), "hidden": {},  # your column choices, remembered per object
        "load_id": 0, "detail_id": 0,
    }

    # ---- data ----

    def get_full(resource, record_id):
        return client.get(resource, id=record_id, **full_detail_params(resource)).json()

    async def fetch_full(resource, record_id):
        try:
            return await run.io_bound(get_full, resource, record_id)
        except Exception as e:
            ui.notify(f"Could not load record {record_id}: {e}", type="negative")
            return None

    async def load(name, params):
        # A slow response for an earlier object must not land on top of a later one
        state["load_id"] += 1
        load_id = state["load_id"]
        resource = RESOURCES[name]
        state.update(resource=resource, name=name, params=dict(params))

        drawer.hide()
        state["detail_id"] += 1
        table.rows, table.selected = [], []
        table.props("loading")
        param_name.set_options(sorted(resource.LIST.query_params), value=None)
        refresh_selection()
        show_params.refresh()
        count.text = "Loading…"

        effective_params = resolve_list_params(params)
        try:
            rows = await run.io_bound(list_record, client, resource, **effective_params) or []
        except Exception as e:
            if load_id == state["load_id"]:
                table.props(remove="loading")
                count.text = "Load failed"
                ui.notify(f"Could not load {name}: {e}", type="negative")
            return
        if load_id != state["load_id"]:
            return

        # Nested values are only shown in the detail panel, so don't send them to the table
        table.rows = [{k: v for k, v in r.items() if is_simple(v)} for r in rows]
        state["fields"] = list(dict.fromkeys(k for r in table.rows for k in r))
        state["noisy"] = noisy_fields(table.rows, state["fields"])
        table.props(remove="loading")
        count.text = f"{len(rows):,} records"
        show_columns()
        column_list.refresh()

    def update_local_row(record_id, changes):
        row = next((r for r in table.rows if r["id"] == record_id), None)
        if row is not None:
            row.update({k: v for k, v in changes.items() if is_simple(v)})
            table.update()

    # ---- columns ----

    def hidden():
        chosen = state["hidden"].get(state["name"])
        return state["noisy"] if chosen is None else chosen

    def show_columns():
        hide = hidden()
        shown = [f for f in state["fields"] if f not in hide]
        table.columns = [
            {"name": f, "label": f, "field": f, "sortable": True, "align": "left"} for f in shown
        ]
        columns_button.text = f"Columns {len(shown)}/{len(state['fields'])}"

    def toggle_column(field, visible):
        state["hidden"][state["name"]] = hidden() - {field} if visible else hidden() | {field}
        show_columns()

    def set_hidden(fields):  # None goes back to the defaults
        state["hidden"][state["name"]] = fields
        show_columns()
        column_list.refresh()

    @ui.refreshable
    def column_list():
        hide = hidden()
        for f in state["fields"]:
            box = ui.checkbox(f, value=f not in hide,
                              on_change=lambda e, f=f: toggle_column(f, e.value))
            box.bind_visibility_from(column_search, "value",
                                     lambda text, f=f: (text or "").lower() in f.lower())

    # ---- filters ----

    @ui.refreshable
    def show_params():
        for k, v in state["params"].items():
            ui.chip(f"{k} = {v}", removable=True,
                    on_value_change=lambda e, k=k: remove_param(k)).props("outline square dense")

    async def add_param():
        if not param_name.value:
            ui.notify("Pick a filter")
            return
        params = {**state["params"], param_name.value: param_value.value}
        param_value.value = ""
        filter_menu.close()
        await load(state["name"], params)

    async def remove_param(k):
        await load(state["name"], {p: v for p, v in state["params"].items() if p != k})

    # ---- selection ----

    def refresh_selection():
        n = len(table.selected)
        selection_bar.set_visibility(n > 0)
        selection_label.text = f"{n} selected"
        edit_button.set_visibility(n == 1)

    def clear_selection():
        table.selected = []
        refresh_selection()

    # ---- detail panel ----

    async def show_detail(record_id):
        state["detail_id"] += 1
        detail_id, resource, name = state["detail_id"], state["resource"], state["name"]
        record = await fetch_full(resource, record_id)
        if record is None or detail_id != state["detail_id"]:
            return
        detail.clear()
        with detail:
            with ui.row().classes("items-center w-full no-wrap gap-1"):
                ui.label(f"{name} {record_id}").classes("text-lg font-semibold grow")
                ui.button("Edit", icon="edit", on_click=lambda: open_edit(record_id)).props("flat dense")
                ui.button(icon="close", on_click=drawer.hide).props("flat dense round color=grey")
            with ui.element("div").classes("kv"):
                for k, v in record.items():
                    if is_simple(v):
                        ui.label(k).classes("muted")
                        ui.label("–" if v in (None, "") else str(v))
            for k, v in record.items():
                if not is_simple(v) and v:
                    with ui.expansion(f"{k} ({len(v)})").classes("w-full").props("dense"):
                        ui.code(json.dumps(v, indent=2), language="json").classes("w-full")
        drawer.show()

    # ---- edit one ----

    async def open_edit(record_id):
        resource, name = state["resource"], state["name"]  # fixed for the life of the dialog
        record = await fetch_full(resource, record_id)
        if record is None:
            return
        inputs = {}

        with ui.dialog().props("persistent") as dialog, ui.card().classes("w-[720px] max-w-full gap-3"):
            ui.label(f"Edit {name} {record_id}").classes("text-lg font-semibold")
            find = ui.input("Find a field").props("clearable").classes("w-full")
            with ui.scroll_area().classes("w-full h-[55vh]"):
                with ui.element("div").classes("grid grid-cols-1 sm:grid-cols-2 gap-3 w-full items-center"):
                    for key, value in record.items():
                        if key in READ_ONLY or not is_simple(value):
                            continue
                        inputs[key] = make_input(key, value).classes("w-full")
                        inputs[key].bind_visibility_from(
                            find, "value", lambda text, key=key: (text or "").lower() in key.lower())

            async def save():
                changes = {}
                for key, widget in inputs.items():
                    new = read_value(widget, record[key])
                    if new != record[key]:
                        changes[key] = new
                if not changes:
                    ui.notify("No changes")
                    return
                save_button.props("loading")
                try:
                    await run.io_bound(client.create, resource, json=[{"id": int(record_id), **changes}])
                except Exception as e:
                    ui.notify(f"Not saved: {e}", type="negative")
                    return
                finally:
                    save_button.props(remove="loading")
                update_local_row(record_id, changes)
                ui.notify(f"Updated {', '.join(changes)}", type="positive")
                dialog.close()
                if drawer.value:
                    await show_detail(record_id)

            with ui.row().classes("w-full justify-end"):
                ui.button("Cancel", on_click=dialog.close).props("flat")
                save_button = ui.button("Save", on_click=save)
        dialog.on("hide", dialog.delete)
        dialog.open()

    # ---- edit many ----

    async def open_bulk():
        resource, name = state["resource"], state["name"]  # fixed for the life of the dialog
        pending = [int(r["id"]) for r in table.selected]
        if not pending:
            return
        sample = await fetch_full(resource, pending[0])
        if sample is None:
            return
        fields = sorted(k for k, v in sample.items() if is_simple(v) and k not in READ_ONLY)
        total = len(pending)
        widget = None

        with ui.dialog().props("persistent") as dialog, ui.card().classes("w-[440px] max-w-full gap-3"):
            ui.label(f"Bulk update {name}").classes("text-lg font-semibold")
            field = ui.select(fields, label="Field", with_input=True,
                              on_change=lambda: pick_field()).classes("w-full")
            value_slot = ui.element("div").classes("w-full")
            progress = ui.linear_progress(value=0, show_value=False).classes("w-full")
            progress.set_visibility(False)
            status = ui.label("The same value is written to every selected record.").classes("muted text-sm")
            errors = ui.column().classes("w-full gap-1 text-sm text-negative")

            def pick_field():
                nonlocal widget
                value_slot.clear()
                original = sample.get(field.value)
                with value_slot:
                    if isinstance(original, bool):
                        widget = ui.select({True: "true", False: "false"}, label="New value")
                    elif isinstance(original, (int, float)):
                        widget = ui.number("New value", precision=0 if isinstance(original, int) else None)
                    else:
                        widget = ui.input("New value")
                    widget.classes("w-full")

            async def apply():
                nonlocal pending
                if not field.value:
                    ui.notify("Pick a field")
                    return
                original = sample.get(field.value)
                value = read_value(widget, original)
                if value is None and original is not None:
                    ui.notify("Enter a value")
                    return

                field.disable()
                widget.disable()
                cancel_button.disable()
                apply_button.props("loading")
                errors.clear()
                progress.set_visibility(True)
                failed = []
                for batch in batched(pending, BATCH_SIZE):
                    payload = [{"id": i, field.value: value} for i in batch]
                    try:
                        await run.io_bound(client.create, resource, json=payload)
                    except Exception as e:
                        failed.extend(batch)
                        with errors:
                            ui.label(f"ids {batch[0]} to {batch[-1]}: {e}")
                        continue
                    for i in batch:
                        update_local_row(i, {field.value: value})
                    done.update(batch)
                    progress.value = len(done) / total
                    status.text = f"{len(done)} of {total} updated"

                pending = failed
                apply_button.props(remove="loading")
                cancel_button.enable()
                if failed:
                    status.text = f"{len(done)} of {total} updated, {len(failed)} failed"
                    apply_button.text = f"Retry {len(failed)}"
                    cancel_button.text = "Close"
                else:
                    ui.notify(f"Updated {total} records", type="positive")
                    dialog.close()

            done = set()
            with ui.row().classes("w-full justify-end"):
                cancel_button = ui.button("Cancel", on_click=dialog.close).props("flat")
                apply_button = ui.button(f"Update {total} records", on_click=apply)
        dialog.on("hide", dialog.delete)
        dialog.open()

    # ---- layout ----

    with ui.header().classes("bar items-center gap-3 px-4 py-2"):
        ui.label("Halo Toolkit").classes("text-base font-semibold")
        ui.select(sorted(RESOURCES), value=START_OBJECT, with_input=True,
                  on_change=lambda e: load(e.value, {}) if e.value else None,
                  ).props('aria-label="Object"').classes("w-52")
        ui.space()
        search = ui.input(placeholder="Search these rows").props("clearable").classes("w-72")
        with search.add_slot("prepend"):
            ui.icon("search").classes("text-lg")

    with ui.right_drawer(value=False).props("width=420 bordered overlay") as drawer:
        detail = ui.column().classes("w-full gap-3")

    with ui.row().classes("items-center w-full gap-2 min-h-[36px]"):
        with ui.button("Filter", icon="add").props("outline dense").classes("px-2"):
            with ui.menu().props("no-parent-event") as filter_menu:
                with ui.column().classes("p-3 w-72 gap-3"):
                    param_name = ui.select([], label="Parameter", with_input=True).classes("w-full")
                    param_value = ui.input("Value").classes("w-full").on("keydown.enter", add_param)
                    ui.button("Add filter", on_click=add_param).classes("w-full")
        filter_menu.parent_slot.parent.on_click(filter_menu.open)
        with ui.row().classes("items-center gap-1"):
            show_params()
        ui.space()
        with ui.row().classes("items-center gap-2") as selection_bar:
            selection_label = ui.label().classes("font-medium")
            edit_button = ui.button("Edit", on_click=lambda: open_edit(table.selected[0]["id"])).props("outline dense").classes("px-3")
            ui.button("Bulk update", on_click=open_bulk).props("dense").classes("px-3")
            ui.button("Clear", on_click=clear_selection).props("flat dense")
        count = ui.label().classes("muted text-sm")
        with ui.button("Columns", icon="view_column").props("outline dense").classes("px-2") as columns_button:
            with ui.menu().props("no-parent-event") as column_menu:
                with ui.column().classes("p-3 w-72 gap-2"):
                    column_search = ui.input("Find a column").props("clearable").classes("w-full")
                    with ui.row().classes("gap-1"):
                        ui.button("Default", on_click=lambda: set_hidden(None)).props("flat dense")
                        ui.button("All", on_click=lambda: set_hidden(set())).props("flat dense")
                        ui.button("None", on_click=lambda: set_hidden(set(state["fields"]))).props("flat dense")
                    with ui.scroll_area().classes("w-full h-72"):
                        with ui.column().classes("gap-2"):
                            column_list()
        columns_button.on_click(column_menu.open)

    table = ui.table(
        columns=[], rows=[], row_key="id", selection="multiple", pagination=25,
        on_select=refresh_selection,
    ).classes("grid-table w-full").props('flat dense :rows-per-page-options="[25, 50, 100, 0]"')
    table.add_slot("body-cell", """
        <q-td :props="props">
          <span v-if="props.value === null || props.value === undefined || props.value === ''" class="muted">–</span>
          <span v-else-if="props.value === false" class="muted">false</span>
          <span v-else>{{ props.value }}</span>
        </q-td>
    """)
    table.on("rowClick", lambda e: show_detail(e.args[1]["id"]))
    search.bind_value_to(table, "filter", lambda text: text or "")
    refresh_selection()

    ui.timer(0, lambda: load(START_OBJECT, START_PARAMS), once=True)


def main():
    if _nicegui_import_error is not None:
        print(
            "halopy-ui needs the 'ui' extra. Install it with: pip install halopy[ui]",
            file=sys.stderr,
        )
        raise SystemExit(1)

    parser = argparse.ArgumentParser(description="Halo Toolkit")
    parser.add_argument("--config", help="path to the .env file with your Halo credentials")
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args()

    client = HaloClient.from_env_file(args.config)
    apply_theme()

    ui.run(
        lambda: build_page(client),
        title="Halo Toolkit",
        host="127.0.0.1",  # this UI can write to Halo, so keep it off the network
        port=args.port,
        dark=True,  # follow the operating system
        reload=False,
    )


if __name__ == "__main__":
    main()