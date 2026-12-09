import base64
import io
import json
import traceback
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

import pandas as pd
import streamlit as st

from pdf_exporter import generate_assets_zip, generate_menu_pdf, sanitize_filename
from scraper import run_grabfood_scrape

APP_DIR = Path(__file__).resolve().parent
CONFIG_FILE = APP_DIR / "user_settings.json"
MAX_LINKS = 10


def load_settings() -> Dict[str, Any]:
    defaults = {
        "pdf_layout": "Catalog Grid (2 per row)",
        "scroll_speed": "Standard (0.6s)",
        "download_images": True,
    }
    if CONFIG_FILE.exists():
        try:
            saved = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            defaults.update(saved)
        except Exception:
            pass
    return defaults


def save_settings(data: Dict[str, Any]) -> None:
    CONFIG_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")


def bytes_to_data_uri(img_bytes: bytes | None) -> str:
    if not img_bytes:
        return ""
    b64 = base64.b64encode(img_bytes).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"


def init_link_state() -> None:
    if "grab_links" not in st.session_state:
        st.session_state["grab_links"] = [""]
    for idx, val in enumerate(st.session_state["grab_links"]):
        w_key = f"grab_url_input_{idx}"
        if w_key not in st.session_state:
            st.session_state[w_key] = val


def sync_inputs_to_links(new_links: List[str]) -> None:
    capped = (new_links or [""])[:MAX_LINKS]
    st.session_state["grab_links"] = capped
    for key in list(st.session_state.keys()):
        if key.startswith("grab_url_input_"):
            del st.session_state[key]
    for idx, url_val in enumerate(capped):
        st.session_state[f"grab_url_input_{idx}"] = url_val


def get_store_items(
    store: Dict[str, Any],
    store_idx: int,
    edited_overrides: Dict[str, Dict[str, Any]] | None = None,
    active_categories: set[str] | None = None,
) -> List[Dict[str, Any]]:
    """Returns filtered, edited items for a single store (never merged with other stores)."""
    overrides = edited_overrides or {}
    out: List[Dict[str, Any]] = []

    for i_idx, item in enumerate(store.get("items", [])):
        row_key = f"{store_idx}:{i_idx}"
        ov = overrides.get(row_key, {})

        include = ov.get("Include", item.get("include", True))
        if not include:
            continue

        cat = str(ov.get("Category", item.get("category", "Menu")) or "Menu").strip()
        if active_categories is not None and cat not in active_categories:
            continue

        out.append(
            {
                "category": cat,
                "food_name": str(ov.get("Food Name", item.get("food_name", "")) or "").strip(),
                "price": str(ov.get("Price", item.get("price", "")) or "").strip(),
                "description": str(ov.get("Description", item.get("description", "")) or "").strip(),
                "image_bytes": item.get("image_bytes"),
                "image_url": item.get("image_url", ""),
            }
        )

    return out


def build_single_store_zip(
    store_name: str,
    source_url: str,
    items: List[Dict[str, Any]],
    pdf_layout: str,
    notes: str,
    date_stamp: str,
    folder_prefix: str = "",
) -> bytes:
    """Creates a store-specific bundle containing its own PDF, Excel, and photos/ folder."""
    store_slug = sanitize_filename(store_name, "GrabFood_Store")
    base_dir = f"{folder_prefix.strip('/')}/{store_slug}" if folder_prefix else store_slug

    pdf_bytes = generate_menu_pdf(
        restaurant_name=store_name,
        source_url=source_url,
        items=items,
        layout_mode=pdf_layout,
        notes=notes,
    )
    raw_store_zip = generate_assets_zip(
        restaurant_name=store_name,
        source_url=source_url,
        items=items,
    )

    out_buf = io.BytesIO()
    with zipfile.ZipFile(out_buf, "w", compression=zipfile.ZIP_DEFLATED) as dst_zip:
        dst_zip.writestr(f"{base_dir}/{store_slug}_Menu_{date_stamp}.pdf", pdf_bytes)

        with zipfile.ZipFile(io.BytesIO(raw_store_zip), "r") as src_zip:
            for member in src_zip.infolist():
                if member.is_dir():
                    continue
                member_name = member.filename
                lower_name = member_name.lower()
                if lower_name.endswith(".xlsx") or lower_name.endswith(".xls"):
                    dst_zip.writestr(
                        f"{base_dir}/{store_slug}_Menu_{date_stamp}.xlsx",
                        src_zip.read(member_name),
                    )
                else:
                    clean_rel = member_name.lstrip("/")
                    if not clean_rel.startswith("photos/"):
                        clean_rel = f"photos/{Path(clean_rel).name}"
                    dst_zip.writestr(f"{base_dir}/{clean_rel}", src_zip.read(member_name))

    return out_buf.getvalue()


def build_all_separated_zip(
    stores: List[Dict[str, Any]],
    selected_indices: List[int],
    edited_overrides: Dict[str, Dict[str, Any]],
    active_categories: set[str] | None,
    pdf_layout: str,
    notes: str,
    date_stamp: str,
) -> bytes:
    """Bundles each selected store's separate PDF, Excel, and photos/ folder into one ZIP."""
    bundle_buf = io.BytesIO()
    used_folders: Dict[str, int] = {}

    with zipfile.ZipFile(bundle_buf, "w", compression=zipfile.ZIP_DEFLATED) as master_zip:
        for s_idx in selected_indices:
            store = stores[s_idx]
            s_name = str(store.get("restaurant_name", f"Store_{s_idx + 1}") or f"Store_{s_idx + 1}").strip()
            s_items = get_store_items(store, s_idx, edited_overrides, active_categories)
            if not s_items:
                continue

            slug = sanitize_filename(s_name, f"Store_{s_idx + 1}")
            count = used_folders.get(slug, 0) + 1
            used_folders[slug] = count
            folder_name = slug if count == 1 else f"{slug}_{count}"

            single_zip_bytes = build_single_store_zip(
                store_name=s_name,
                source_url=store.get("source_url", ""),
                items=s_items,
                pdf_layout=pdf_layout,
                notes=notes,
                date_stamp=date_stamp,
                folder_prefix="",
            )

            with zipfile.ZipFile(io.BytesIO(single_zip_bytes), "r") as sz:
                for info in sz.infolist():
                    if info.is_dir():
                        continue
                    rel_path = info.filename
                    if rel_path.startswith(f"{slug}/"):
                        rel_path = rel_path[len(slug) + 1 :]
                    master_zip.writestr(f"{folder_name}/{rel_path}", sz.read(info.filename))

    return bundle_buf.getvalue()


st.set_page_config(
    page_title="GrabFood Menu & Photo Downloader",
    page_icon="🍜",
    layout="wide",
)

st.markdown(
    """
    <style>
    .stButton > button[kind="primary"] {
        background-color: #00B14F;
        border-color: #00B14F;
        color: white;
        font-weight: 600;
    }
    .stButton > button[kind="primary"]:hover {
        background-color: #009642;
        border-color: #009642;
    }
    .block-container {
        padding-top: 1.5rem;
        padding-bottom: 2.5rem;
    }
    </style>
    """,
    unsafe_allow_html=True,
)

init_link_state()
settings = load_settings()

# --- SIDEBAR: EXPORT & SCRAPING OPTIONS ---
with st.sidebar:
    st.header("⚙️ Export & Scraping Options")
    st.caption(f"Supports up to {MAX_LINKS} GrabFood links per batch.")
    st.caption("Each store keeps its own separate PDF, Excel & photo folder.")

    pdf_layout = st.radio(
        "PDF Layout Style",
        ["Catalog Grid (2 per row)", "Compact Table List"],
        index=0 if "Grid" in settings.get("pdf_layout", "") else 1,
    )

    scroll_options = ["Fast (0.4s)", "Standard (0.6s)", "Thorough for Long Menus (1.0s)"]
    saved_scroll = settings.get("scroll_speed", "Standard (0.6s)")
    scroll_choice = st.selectbox(
        "Menu Scroll Speed",
        scroll_options,
        index=scroll_options.index(saved_scroll) if saved_scroll in scroll_options else 1,
        help="Use 'Thorough' if a store has many categories or lazy-loaded photos.",
    )
    scroll_delay_map = {
        "Fast (0.4s)": 0.4,
        "Standard (0.6s)": 0.6,
        "Thorough for Long Menus (1.0s)": 1.0,
    }

    download_images = st.checkbox(
        "Download food photos (up to 1200px)",
        value=bool(settings.get("download_images", True)),
    )

    if st.button("💾 Save Preferences", use_container_width=True):
        save_settings(
            {
                "pdf_layout": pdf_layout,
                "scroll_speed": scroll_choice,
                "download_images": download_images,
            }
        )
        st.success("Preferences saved!")

# --- HEADER & STEP 1: MULTI-LINK INPUT ---
st.title("🍜 GrabFood Menu & Photo Downloader")
st.caption(
    f"Add up to **{MAX_LINKS} GrabFood links**, choose which stores to export, and get **separate PDFs, Excel files, and photo folders** per store."
)

with st.container(border=True):
    st.subheader(f"1. Add GrabFood Links (Max {MAX_LINKS})")

    with st.expander("📋 Quick Paste Multiple Links (one URL per line)", expanded=True):
        bulk_text = st.text_area(
            "Paste multiple GrabFood URLs",
            placeholder="https://food.grab.com/my/en/restaurant/store-1/...\nhttps://food.grab.com/my/en/restaurant/store-2/...",
            height=90,
            key="bulk_paste_textarea",
            label_visibility="collapsed",
        )
        if st.button("Apply Pasted Links", key="apply_pasted_links_btn"):
            pasted = [ln.strip() for ln in bulk_text.splitlines() if ln.strip()][:MAX_LINKS]
            if pasted:
                sync_inputs_to_links(pasted)
                st.rerun()

    links: List[str] = st.session_state["grab_links"]
    updated_links: List[str] = []

    for idx, existing_url in enumerate(links):
        w_key = f"grab_url_input_{idx}"
        if w_key not in st.session_state:
            st.session_state[w_key] = existing_url

        col_num, col_inp, col_rem = st.columns([0.5, 8.5, 1.0], vertical_alignment="center")
        with col_num:
            st.markdown(f"**#{idx + 1}**")
        with col_inp:
            val = st.text_input(
                f"GrabFood URL {idx + 1}",
                placeholder="https://food.grab.com/my/en/restaurant/...",
                label_visibility="collapsed",
                key=w_key,
            )
            updated_links.append(val)
        with col_rem:
            if len(links) > 1 and st.button("✖", key=f"remove_link_{idx}", help="Remove this link"):
                current_vals = [
                    st.session_state.get(f"grab_url_input_{j}", "")
                    for j in range(len(links))
                ]
                remaining = [u for j, u in enumerate(current_vals) if j != idx]
                sync_inputs_to_links(remaining)
                st.rerun()

    st.session_state["grab_links"] = updated_links

    c_add, c_clear, c_spacer, c_go = st.columns([1.6, 1.4, 3.5, 2.2], vertical_alignment="center")
    with c_add:
        add_disabled = len(st.session_state["grab_links"]) >= MAX_LINKS
        if st.button(
            f"➕ Add Link ({len(st.session_state['grab_links'])}/{MAX_LINKS})",
            disabled=add_disabled,
            use_container_width=True,
        ):
            current_vals = [
                st.session_state.get(f"grab_url_input_{j}", "")
                for j in range(len(st.session_state["grab_links"]))
            ]
            current_vals.append("")
            sync_inputs_to_links(current_vals)
            st.rerun()
    with c_clear:
        if st.button("↺ Reset Links", use_container_width=True):
            sync_inputs_to_links([""])
            st.rerun()
    with c_go:
        start_btn = st.button("🚀 Extract Menus", type="primary", use_container_width=True)

if start_btn:
    valid_urls: List[str] = []
    invalid_urls: List[str] = []
    for raw in st.session_state["grab_links"]:
        cleaned = raw.strip()
        if not cleaned:
            continue
        if cleaned.startswith(("http://", "https://")):
            if cleaned not in valid_urls:
                valid_urls.append(cleaned)
        else:
            invalid_urls.append(cleaned)

    valid_urls = valid_urls[:MAX_LINKS]

    if invalid_urls:
        st.warning(f"Ignored invalid URL(s) not starting with https://: {', '.join(invalid_urls)}")

    if not valid_urls:
        st.error("Please enter at least one valid GrabFood link starting with https://")
    else:
        scraped_stores: List[Dict[str, Any]] = []
        total_urls = len(valid_urls)

        with st.status(f"Extracting {total_urls} GrabFood store(s)...", expanded=True) as status_box:
            for u_idx, target_url in enumerate(valid_urls, start=1):
                status_box.write(f"**[{u_idx}/{total_urls}]** Loading `{target_url}`")

                def make_step_cb(prefix: str):
                    def _cb(msg: str) -> None:
                        status_box.write(f"• {prefix}: {msg}")
                    return _cb

                try:
                    store_data = run_grabfood_scrape(
                        url=target_url,
                        scroll_delay=scroll_delay_map[scroll_choice],
                        download_images=download_images,
                        progress_cb=make_step_cb(f"Store {u_idx}"),
                    )
                    scraped_stores.append(store_data)
                except Exception as exc:
                    full_tb = traceback.format_exc()
                    st.error(f"Store {u_idx} failed ({target_url}) — {type(exc).__name__}: {exc}")
                    with st.expander(f"Traceback for Store {u_idx}"):
                        st.code(full_tb, language="python")

            total_dishes = sum(len(s.get("items", [])) for s in scraped_stores)
            st.session_state["scraped_stores"] = scraped_stores
            st.session_state["edited_overrides"] = {}
            for idx in range(len(scraped_stores)):
                st.session_state[f"store_export_sel_{idx}"] = True

            if scraped_stores:
                status_box.update(
                    label=f"Finished {len(scraped_stores)}/{total_urls} store(s) ({total_dishes} total dishes).",
                    state="complete",
                    expanded=False,
                )
            else:
                status_box.update(label="No stores were extracted.", state="error", expanded=True)

# --- STEP 2: SELECT STORES, REVIEW & EDIT ITEMS ---
stores: List[Dict[str, Any]] = st.session_state.get("scraped_stores", [])
if stores:
    st.divider()
    st.subheader("2. Select Stores & Review Menu Items")

    b_all, b_none, _ = st.columns([1.5, 1.5, 5.0])
    with b_all:
        if st.button("✅ Select All Stores", use_container_width=True):
            for i in range(len(stores)):
                st.session_state[f"store_export_sel_{i}"] = True
            st.rerun()
    with b_none:
        if st.button("☐ Clear All Stores", use_container_width=True):
            for i in range(len(stores)):
                st.session_state[f"store_export_sel_{i}"] = False
            st.rerun()

    selected_store_indices: List[int] = []
    for s_idx, st_info in enumerate(stores):
        s_name = st_info.get("restaurant_name", f"Store {s_idx + 1}")
        s_items = st_info.get("items", [])
        s_imgs = sum(1 for x in s_items if x.get("image_bytes"))

        with st.container(border=True):
            c_chk, c_info = st.columns([1.8, 8.2], vertical_alignment="center")
            with c_chk:
                checked = st.checkbox(
                    "Export Store",
                    value=st.session_state.get(f"store_export_sel_{s_idx}", True),
                    key=f"store_export_sel_{s_idx}",
                )
                if checked:
                    selected_store_indices.append(s_idx)
            with c_info:
                st.markdown(f"**{s_name}**")
                st.caption(f"{len(s_items)} dishes • {s_imgs} photos • {st_info.get('source_url', '')}")

    all_cats = sorted(
        {
            str(it.get("category", "Menu") or "Menu").strip()
            for s_idx in selected_store_indices
            for it in stores[s_idx].get("items", [])
        }
    )

    col_n1, col_n2 = st.columns([2, 2])
    with col_n1:
        pdf_notes = st.text_input(
            "Optional Header Note (applied to each store's PDF)",
            placeholder="e.g., Q4 Menu Check | Delivery",
        )
    with col_n2:
        selected_cats = st.multiselect(
            "Filter Categories",
            options=all_cats,
            default=all_cats,
            placeholder="All categories",
        )

    active_cat_set = set(selected_cats) if selected_cats else set(all_cats)
    overrides: Dict[str, Dict[str, Any]] = st.session_state.get("edited_overrides", {})

    for s_idx in selected_store_indices:
        store = stores[s_idx]
        s_name = str(store.get("restaurant_name", f"Store {s_idx + 1}") or f"Store {s_idx + 1}").strip()

        rows: List[Dict[str, Any]] = []
        r_keys: List[str] = []
        for i_idx, it in enumerate(store.get("items", [])):
            rk = f"{s_idx}:{i_idx}"
            ov = overrides.get(rk, {})
            cat_val = str(ov.get("Category", it.get("category", "Menu")) or "Menu").strip()
            if active_cat_set and cat_val not in active_cat_set:
                continue
            r_keys.append(rk)
            rows.append(
                {
                    "Include": ov.get("Include", it.get("include", True)),
                    "Photo": bytes_to_data_uri(it.get("image_bytes")),
                    "Category": cat_val,
                    "Food Name": ov.get("Food Name", it.get("food_name", "")),
                    "Price": ov.get("Price", it.get("price", "")),
                    "Description": ov.get("Description", it.get("description", "")),
                }
            )

        with st.expander(f"📋 {s_name} — {len(rows)} item(s) shown", expanded=(len(selected_store_indices) == 1)):
            if not rows:
                st.info("No dishes match the active category filter for this store.")
            else:
                edited_df = st.data_editor(
                    pd.DataFrame(rows),
                    use_container_width=True,
                    hide_index=True,
                    num_rows="fixed",
                    key=f"editor_store_{s_idx}",
                    column_config={
                        "Include": st.column_config.CheckboxColumn("Include", width="small"),
                        "Photo": st.column_config.ImageColumn("Photo", width="small"),
                        "Category": st.column_config.TextColumn("Category", width="medium"),
                        "Food Name": st.column_config.TextColumn("Food Name", width="large"),
                        "Price": st.column_config.TextColumn("Price", width="small"),
                        "Description": st.column_config.TextColumn("Description", width="large"),
                    },
                )
                for pos, (_, r) in enumerate(edited_df.iterrows()):
                    if pos < len(r_keys):
                        overrides[r_keys[pos]] = {
                            "Include": bool(r.get("Include", True)),
                            "Category": str(r.get("Category", "Menu") or "Menu"),
                            "Food Name": str(r.get("Food Name", "") or ""),
                            "Price": str(r.get("Price", "") or ""),
                            "Description": str(r.get("Description", "") or ""),
                        }

    st.session_state["edited_overrides"] = overrides

    # --- STEP 3: SEPARATED DOWNLOADS ---
    st.divider()
    st.subheader("3. Download Separated Store Packages")
    st.caption(
        "Each store gets its **own PDF**, **own Excel file**, and **own photos/ folder**—never mixed together."
    )

    date_stamp = datetime.now().strftime("%Y%m%d")
    ready_stores: List[tuple[int, str, List[Dict[str, Any]]]] = []

    for s_idx in selected_store_indices:
        store = stores[s_idx]
        s_name = str(store.get("restaurant_name", f"Store_{s_idx + 1}") or f"Store_{s_idx + 1}").strip()
        s_items = get_store_items(store, s_idx, overrides, active_cat_set if all_cats else None)
        if s_items:
            ready_stores.append((s_idx, s_name, s_items))

    if not ready_stores:
        st.info("Select at least one store with included items to download.")
    else:
        all_sep_zip = build_all_separated_zip(
            stores=stores,
            selected_indices=[x[0] for x in ready_stores],
            edited_overrides=overrides,
            active_categories=active_cat_set if all_cats else None,
            pdf_layout=pdf_layout,
            notes=pdf_notes,
            date_stamp=date_stamp,
        )

        st.download_button(
            label=f"📦 Download All Selected Stores Separated (.ZIP) — {len(ready_stores)} Store Folder(s)",
            data=all_sep_zip,
            file_name=f"GrabFood_Separated_Stores_{date_stamp}.zip",
            mime="application/zip",
            type="primary",
            use_container_width=True,
        )

        st.markdown("**Or download an individual store's separated bundle (PDF + Excel + photos/):**")
        for s_idx, s_name, s_items in ready_stores:
            s_slug = sanitize_filename(s_name, f"Store_{s_idx + 1}")
            single_zip = build_single_store_zip(
                store_name=s_name,
                source_url=stores[s_idx].get("source_url", ""),
                items=s_items,
                pdf_layout=pdf_layout,
                notes=pdf_notes,
                date_stamp=date_stamp,
                folder_prefix="",
            )
            st.download_button(
                label=f"📁 {s_name} ({len(s_items)} items) — PDF + Excel + photos/",
                data=single_zip,
                file_name=f"{s_slug}_{date_stamp}.zip",
                mime="application/zip",
                key=f"dl_single_store_{s_idx}",
                use_container_width=True,
            )