import asyncio
import json
import os
import queue
import re
import sys
import threading
from io import BytesIO
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import httpx
from bs4 import BeautifulSoup, Tag
from PIL import Image

from crawl4ai import AsyncWebCrawler, BrowserConfig, CacheMode, CrawlerRunConfig

APP_DIR = Path(__file__).resolve().parent

PRICE_PATTERN = re.compile(
    r"(?:(?:RM|SGD|MYR|PHP|THB|IDR|VND|\$|€|£)\s*)?\b\d{1,4}\.\d{2}\b",
    re.IGNORECASE,
)

IGNORE_PHRASES = {
    "we'll be ready to serve you soon",
    "preparing the ingredients to cook up a storm",
    "foodpanda taiwan has officially moved to grab",
    "download the grab app",
    "head over to the grab",
}

LOW_RES_QUERY_KEYS = {"w", "h", "width", "height", "size", "quality", "q", "resize"}


def _guess_restaurant_name_from_url(url: str) -> str:
    try:
        parts = [p for p in urlparse(url).path.split("/") if p]
        if "restaurant" in parts:
            idx = parts.index("restaurant")
            if idx + 1 < len(parts):
                slug = parts[idx + 1]
                slug = re.sub(r"-[a-z0-9]{6,}$", "", slug)
                slug = re.sub(r"-(delivery|pickup)$", "", slug)
                return slug.replace("-", " ").title()
    except Exception:
        pass
    return "GrabFood Restaurant"


def _configure_tls_env() -> None:
    combined_ca = APP_DIR / "combined-ca.pem"
    if combined_ca.exists():
        ca_path = str(combined_ca)
        os.environ.setdefault("SSL_CERT_FILE", ca_path)
        os.environ.setdefault("REQUESTS_CA_BUNDLE", ca_path)
        os.environ.setdefault("CURL_CA_BUNDLE", ca_path)


def _is_banner_noise(text: str) -> bool:
    low = (text or "").strip().lower()
    return any(p in low for p in IGNORE_PHRASES)


def _format_price(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, (int, float)):
        if val <= 0:
            return ""
        if isinstance(val, int) and val >= 1000:
            return f"{val / 100:.2f}"
        return f"{float(val):.2f}"
    text = str(val).strip()
    if not text:
        return ""
    m = PRICE_PATTERN.search(text)
    if m:
        return re.sub(r"\s+", " ", m.group(0)).strip()
    return ""


def _clean_image_url(url: str) -> str:
    raw = (url or "").strip()
    if not raw.startswith(("http://", "https://")):
        return ""
    try:
        parsed = urlparse(raw)
        if not parsed.query:
            return raw
        filtered_q = [
            (k, v)
            for k, v in parse_qsl(parsed.query, keep_blank_values=True)
            if k.lower() not in LOW_RES_QUERY_KEYS
        ]
        return urlunparse(parsed._replace(query=urlencode(filtered_q)))
    except Exception:
        return raw


def _extract_image_url_from_dict(obj: Dict[str, Any]) -> str:
    for key in (
        "imgHref",
        "imgUrl",
        "imageUrl",
        "image_url",
        "photoUrl",
        "photo_url",
        "thumbnailUrl",
        "src",
    ):
        val = obj.get(key)
        if isinstance(val, str) and val.startswith(("http://", "https://")):
            return _clean_image_url(val)
        if isinstance(val, list) and val:
            first = val[0]
            if isinstance(first, str) and first.startswith(("http://", "https://")):
                return _clean_image_url(first)
    return ""


def _extract_image_url_from_card(card: Tag) -> str:
    candidates: List[Tag] = []
    for img in card.find_all("img"):
        classes = " ".join(img.get("class") or [])
        parent_classes = " ".join(
            (img.parent.get("class") or []) if isinstance(img.parent, Tag) else []
        )
        if "realImage" in classes or "menuItemPhoto" in parent_classes:
            candidates.insert(0, img)
        else:
            candidates.append(img)

    for img in candidates:
        for attr in ("src", "data-src", "data-lazy-src", "srcset"):
            raw_val = (img.get(attr) or "").strip()
            if not raw_val:
                continue
            if attr == "srcset":
                parts = [p.strip() for p in raw_val.split(",") if p.strip()]
                best_url = ""
                best_score = -1
                for part in parts:
                    tokens = part.split()
                    candidate_url = tokens[0]
                    score = 0
                    if len(tokens) > 1:
                        m = re.match(r"^(\d+)([wx])$", tokens[1].lower())
                        if m:
                            score = int(m.group(1))
                    if candidate_url.startswith(("http://", "https://")) and score >= best_score:
                        best_score = score
                        best_url = candidate_url
                if best_url:
                    return _clean_image_url(best_url)
            else:
                first_url = raw_val.split(",")[0].strip().split(" ")[0]
                if first_url.startswith(("http://", "https://")):
                    return _clean_image_url(first_url)
    return ""


def _find_nearest_category(card: Tag, default_cat: str = "Menu") -> str:
    curr: Optional[Tag] = card
    steps = 0
    while curr is not None and steps < 25:
        prev = curr.find_previous_sibling()
        sibling_steps = 0
        while prev is not None and sibling_steps < 8:
            if isinstance(prev, Tag):
                heading = prev.find(["h2", "h3"]) if prev.name not in ("h2", "h3") else prev
                if isinstance(heading, Tag):
                    h_text = re.sub(r"\s+", " ", heading.get_text(" ", strip=True)).strip()
                    if (
                        h_text
                        and len(h_text) <= 90
                        and not PRICE_PATTERN.search(h_text)
                        and not _is_banner_noise(h_text)
                        and h_text.lower() not in {"delivery", "pick-up", "pickup", "search"}
                    ):
                        return h_text
            prev = prev.find_previous_sibling()
            sibling_steps += 1
        curr = curr.parent if isinstance(curr.parent, Tag) else None
        steps += 1
    return default_cat


def _parse_grabfood_json_payloads(
    payloads: List[Any], fallback_name: str
) -> Tuple[str, List[Dict[str, Any]]]:
    restaurant_name = ""
    items: List[Dict[str, Any]] = []
    seen: Set[Tuple[str, str]] = set()

    def add_item(
        category: str,
        name: str,
        price: str,
        description: str,
        image_url: str,
    ) -> None:
        clean_name = re.sub(r"\s+", " ", (name or "")).strip()
        clean_desc = re.sub(r"\s+", " ", (description or "")).strip()
        if not clean_name or len(clean_name) > 160:
            return
        if _is_banner_noise(clean_name) or _is_banner_noise(clean_desc):
            return
        clean_price = _format_price(price)
        if not clean_price and not image_url:
            return
        key = (clean_name.lower(), clean_price.lower())
        if key in seen:
            return
        seen.add(key)
        items.append(
            {
                "include": True,
                "category": re.sub(r"\s+", " ", (category or "Menu")).strip() or "Menu",
                "food_name": clean_name,
                "price": clean_price,
                "description": clean_desc,
                "image_url": (image_url or "").strip(),
                "image_bytes": None,
            }
        )

    def walk(node: Any, current_cat: str = "Menu") -> None:
        nonlocal restaurant_name
        if isinstance(node, dict):
            for m_key in ("merchant", "restaurant", "store", "storeInfo", "merchantInfo"):
                sub = node.get(m_key)
                if isinstance(sub, dict) and not restaurant_name:
                    for n_key in ("name", "merchantName", "restaurantName", "title"):
                        if isinstance(sub.get(n_key), str) and sub[n_key].strip():
                            restaurant_name = sub[n_key].strip()
                            break

            if not restaurant_name and isinstance(node.get("merchantName"), str) and node["merchantName"].strip():
                restaurant_name = node["merchantName"].strip()

            cat_title = current_cat
            for c_key in ("name", "categoryName", "title"):
                if isinstance(node.get(c_key), str) and node[c_key].strip():
                    for list_key in ("items", "menuItems", "dishes", "products", "entries"):
                        if isinstance(node.get(list_key), list):
                            cand_cat = node[c_key].strip()
                            if not _is_banner_noise(cand_cat):
                                cat_title = cand_cat
                            break

            item_name = None
            for f_key in ("name", "itemName", "foodName", "title"):
                if isinstance(node.get(f_key), str) and node[f_key].strip():
                    item_name = node[f_key].strip()
                    break

            has_price_or_img = any(
                k in node for k in ("price", "priceInMinorUnit", "priceV2", "imgHref", "imageUrl")
            )
            if item_name and has_price_or_img:
                raw_price = node.get("price")
                if raw_price is None and isinstance(node.get("priceV2"), dict):
                    raw_price = node["priceV2"].get("amountDisplay") or node["priceV2"].get("price")
                if raw_price is None and node.get("priceInMinorUnit") is not None:
                    raw_price = node.get("priceInMinorUnit")

                desc = ""
                for d_key in ("description", "desc", "subtitle", "itemDescription"):
                    if isinstance(node.get(d_key), str) and node[d_key].strip():
                        desc = node[d_key].strip()
                        break

                add_item(
                    category=cat_title,
                    name=item_name,
                    price=raw_price,
                    description=desc,
                    image_url=_extract_image_url_from_dict(node),
                )

            for k, v in node.items():
                if k in ("merchant", "restaurant", "store", "storeInfo", "merchantInfo"):
                    continue
                if isinstance(v, (dict, list)):
                    walk(v, cat_title)

        elif isinstance(node, list):
            for elem in node:
                walk(elem, current_cat)

    for payload in payloads:
        walk(payload, "Menu")

    return restaurant_name or fallback_name, items


def _parse_rendered_html(html: str, fallback_name: str) -> Tuple[str, List[Dict[str, Any]]]:
    soup = BeautifulSoup(html or "", "html.parser")

    restaurant_name = fallback_name
    h1 = soup.find("h1")
    if h1 and h1.get_text(" ", strip=True):
        h1_text = re.sub(r"\s+", " ", h1.get_text(" ", strip=True)).strip()
        if not _is_banner_noise(h1_text):
            restaurant_name = h1_text

    items: List[Dict[str, Any]] = []
    seen: Set[Tuple[str, str]] = set()

    menu_cards = soup.select('div[class*="menuItem___"], div[class*="menuItemWrapper___"]')
    for card in menu_cards:
        inner_cards = card.select('div[class*="menuItem___"]')
        if inner_cards and not any(c is card for c in inner_cards):
            continue

        img_url = _extract_image_url_from_card(card)

        info_box = card.select_one('div[class*="menuItemInfo___"]') or card
        lines = [
            ln.strip()
            for ln in info_box.get_text("\n", strip=True).splitlines()
            if ln.strip() and ln.strip() != "+"
        ]
        if not lines:
            continue

        joined = " ".join(lines)
        if _is_banner_noise(joined):
            continue

        price_str = ""
        name_candidate = ""
        desc_parts: List[str] = []

        for ln in lines:
            p_match = PRICE_PATTERN.search(ln)
            if p_match and not price_str:
                price_str = re.sub(r"\s+", " ", p_match.group(0)).strip()
                remainder = PRICE_PATTERN.sub("", ln).strip(" -|•·")
                if remainder and not name_candidate:
                    name_candidate = remainder
                continue

            if not name_candidate:
                name_candidate = ln
            else:
                desc_parts.append(ln)

        if not name_candidate or len(name_candidate) > 150:
            continue

        category = _find_nearest_category(card, "Menu")
        key = (name_candidate.lower(), price_str.lower())
        if key in seen:
            continue
        seen.add(key)

        items.append(
            {
                "include": True,
                "category": category,
                "food_name": name_candidate,
                "price": price_str,
                "description": " ".join(desc_parts)[:300],
                "image_url": img_url,
                "image_bytes": None,
            }
        )

    if items:
        return restaurant_name, items

    current_category = "Menu"
    for el in soup.find_all(["h2", "h3", "div", "li"]):
        tag = el.name
        text_lines = [
            ln.strip()
            for ln in el.get_text("\n", strip=True).splitlines()
            if ln.strip() and ln.strip() != "+"
        ]
        if not text_lines:
            continue

        joined = " ".join(text_lines)
        if _is_banner_noise(joined):
            continue

        price_matches = PRICE_PATTERN.findall(joined)

        if tag in ("h2", "h3") and not price_matches and len(joined) <= 80:
            if joined.lower() not in {"delivery", "pick-up", "pickup", "search"}:
                current_category = joined
            continue

        if len(price_matches) == 1 and len(joined) <= 350:
            nested_price_children = [
                child
                for child in el.find_all(["div", "li"], recursive=True)
                if child is not el and PRICE_PATTERN.search(child.get_text(" ", strip=True))
            ]
            if nested_price_children:
                continue

            price_str = re.sub(r"\s+", " ", price_matches[0]).strip()
            name_candidate = ""
            desc_parts = []
            for ln in text_lines:
                if PRICE_PATTERN.fullmatch(ln):
                    continue
                ln_clean = PRICE_PATTERN.sub("", ln).strip(" -|•·")
                if not ln_clean:
                    continue
                if not name_candidate:
                    name_candidate = ln_clean
                else:
                    desc_parts.append(ln_clean)

            if not name_candidate or len(name_candidate) > 140:
                continue

            img_url = _extract_image_url_from_card(el)
            key = (name_candidate.lower(), price_str.lower())
            if key in seen:
                continue
            seen.add(key)

            items.append(
                {
                    "include": True,
                    "category": current_category,
                    "food_name": name_candidate,
                    "price": price_str,
                    "description": " ".join(desc_parts)[:300],
                    "image_url": img_url,
                    "image_bytes": None,
                }
            )

    return restaurant_name, items


async def _download_single_image(
    client: httpx.AsyncClient,
    url: str,
    max_size_px: int = 1200,
) -> Optional[bytes]:
    if not url or not url.startswith(("http://", "https://")):
        return None
    try:
        resp = await client.get(url, timeout=15.0, follow_redirects=True)
        resp.raise_for_status()
        img = Image.open(BytesIO(resp.content))
        if img.mode in ("RGBA", "P", "LA"):
            bg = Image.new("RGB", img.size, (255, 255, 255))
            if img.mode == "P":
                img = img.convert("RGBA")
            bg.paste(img, mask=img.split()[-1] if "A" in img.mode else None)
            img = bg
        elif img.mode != "RGB":
            img = img.convert("RGB")

        img.thumbnail((max_size_px, max_size_px), Image.Resampling.LANCZOS)
        out = BytesIO()
        img.save(
            out,
            format="JPEG",
            quality=95,
            subsampling=0,
            optimize=True,
        )
        return out.getvalue()
    except Exception:
        return None


async def _scrape_async(
    url: str,
    scroll_delay: float = 0.6,
    download_images: bool = True,
    progress_cb: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    def notify(msg: str) -> None:
        if progress_cb:
            progress_cb(msg)

    _configure_tls_env()
    notify("Launching browser and loading GrabFood page...")

    captured_json: List[Any] = []

    browser_cfg = BrowserConfig(
        headless=True,
        verbose=False,
    )

    run_config = CrawlerRunConfig(
        cache_mode=CacheMode.BYPASS,
        scan_full_page=True,
        scroll_delay=scroll_delay,
        wait_for="css:img",
        page_timeout=60000,
    )

    async with AsyncWebCrawler(config=browser_cfg) as crawler:
        async def _capture_responses(page, **kwargs):
            async def on_response(response):
                try:
                    ct = (response.headers.get("content-type") or "").lower()
                    if "application/json" in ct or "json" in ct:
                        data = await response.json()
                        captured_json.append(data)
                except Exception:
                    pass

            page.on("response", on_response)
            return page

        crawler.crawler_strategy.set_hook("on_page_context_created", _capture_responses)

        notify("Scrolling page and parsing menu cards + high-res photos...")
        result = await crawler.arun(url=url, config=run_config)

    if not result.success:
        raise RuntimeError(
            f"Failed to load page: {result.error_message or 'Unknown browser error'}"
        )

    fallback_name = _guess_restaurant_name_from_url(url)

    restaurant_name, cleaned_items = _parse_rendered_html(
        result.html or "", fallback_name
    )
    if len(cleaned_items) < 2 and captured_json:
        j_name, json_items = _parse_grabfood_json_payloads(
            captured_json, restaurant_name
        )
        if len(json_items) > len(cleaned_items):
            restaurant_name = j_name or restaurant_name
            cleaned_items = json_items

    if download_images and cleaned_items:
        notify(f"Downloading photos for {len(cleaned_items)} menu items...")
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
            "Referer": "https://food.grab.com/",
        }
        sem = asyncio.Semaphore(8)
        ca_bundle = os.environ.get("SSL_CERT_FILE") or True

        async with httpx.AsyncClient(headers=headers, verify=ca_bundle) as client:
            async def fetch_bounded(entry: Dict[str, Any]) -> None:
                async with sem:
                    entry["image_bytes"] = await _download_single_image(
                        client, entry["image_url"]
                    )

            await asyncio.gather(*(fetch_bounded(it) for it in cleaned_items))

    notify("Done!")
    return {
        "restaurant_name": restaurant_name,
        "source_url": url,
        "items": cleaned_items,
    }


def run_grabfood_scrape(
    url: str,
    provider: str = "",
    api_key: str = "",
    scroll_delay: float = 0.6,
    download_images: bool = True,
    progress_cb: Optional[Callable[[str], None]] = None,
    ollama_base_url: str = "",
) -> Dict[str, Any]:
    """Thread-safe synchronous entry point using ProactorEventLoop on Windows."""
    msg_queue: "queue.Queue[tuple[str, Any]]" = queue.Queue()

    def _thread_progress(msg: str) -> None:
        msg_queue.put(("progress", msg))

    def _worker() -> None:
        if sys.platform.startswith("win"):
            loop = asyncio.ProactorEventLoop()
        else:
            loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            res = loop.run_until_complete(
                _scrape_async(
                    url=url,
                    scroll_delay=scroll_delay,
                    download_images=download_images,
                    progress_cb=_thread_progress,
                )
            )
            msg_queue.put(("done", res))
        except BaseException as err:
            msg_queue.put(("error", err))
        finally:
            loop.close()

    worker = threading.Thread(target=_worker, daemon=True)
    worker.start()

    while True:
        kind, payload = msg_queue.get()
        if kind == "progress":
            if progress_cb:
                progress_cb(payload)
        elif kind == "done":
            worker.join(timeout=2)
            return payload
        elif kind == "error":
            worker.join(timeout=2)
            raise payload