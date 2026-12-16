import re
import requests
from typing import List, Optional, Dict, Any
from urllib.parse import quote
from bs4 import BeautifulSoup
from .base import (
    BaseMangaProvider,
    MangaSearchResult,
    ChapterInfo,
    parse_chapter_number,
    normalize_title_key,
    apostrophe_query_variants,
)


class ToonilyProvider(BaseMangaProvider):
    name = "toonily"
    display_name = "Toonily (All & 18+)"
    domains = ["toonily.com", "tnlycdn.com"]
    base_url = "https://toonily.com"

    _QUICK_FILTERS = {
        "popular": "/webtoons/?m_orderby=views",
        "trending": "/webtoons/?m_orderby=trending",
        "latest": "/webtoons/?m_orderby=latest",
        "mature": "/webtoon-genre/mature/",
        "18+": "/webtoon-genre/mature/",
        "adult": "/webtoon-genre/mature/",
        "romance": "/webtoon-genre/romance/",
        "action": "/webtoon-genre/action/",
        "fantasy": "/webtoon-genre/fantasy/",
        "drama": "/webtoon-genre/drama/",
        "harem": "/webtoon-genre/harem/",
        "ecchi": "/webtoon-genre/ecchi/",
    }

    def __init__(self):
        super().__init__()
        self.session.headers.update({
            "Referer": f"{self.base_url}/",
            "Origin": self.base_url,
        })

    def _proxy_cover(self, raw_url: str) -> str:
        if not raw_url:
            return ""
        cleaned = raw_url.strip()
        if cleaned.startswith("//"):
            cleaned = "https:" + cleaned
        return f"/api/proxy/image?url={requests.utils.quote(cleaned)}"

    def parse_url(self, url: str) -> Optional[str]:
        match = re.search(r"toonily\.com/(?:serie|webtoon)/([^/?#]+)", url, re.IGNORECASE)
        if match:
            return match.group(1).strip("/")
        return None

    def _parse_listing_cards(self, soup: BeautifulSoup, limit: int, force_adult: bool = False) -> List[MangaSearchResult]:
        results: List[MangaSearchResult] = []
        seen_ids = set()

        for card in soup.select(".page-item-detail, .c-tabs-item__content"):
            link_el = card.select_one(".post-title a, .item-thumb a")
            if not link_el:
                continue
            href = (link_el.get("href") or "").strip()
            slug = self.parse_url(href)
            if not slug or slug in seen_ids:
                continue
            seen_ids.add(slug)

            title_el = card.select_one(".post-title a, .post-title h3, .post-title h4")
            title = title_el.get_text(" ", strip=True) if title_el else slug
            # Remove inline badge text like "18+" or "HOT" if merged into heading
            badge_el = card.select_one(".manga-title-badges")
            badge_txt = badge_el.get_text(" ", strip=True) if badge_el else ""
            if badge_txt and title.startswith(badge_txt):
                title = title[len(badge_txt):].strip()

            img_el = card.select_one("img")
            raw_cover = ""
            if img_el:
                raw_cover = img_el.get("data-src") or img_el.get("data-lazy-src") or img_el.get("src") or ""

            chap_el = card.select_one(".chapter a, .latest-chap .chapter a")
            latest_chap = chap_el.get_text(strip=True) if chap_el else ""

            is_adult = (
                force_adult
                or "18+" in badge_txt.lower()
                or "mature" in card.get_text(" ", strip=True).lower()
            )

            results.append(MangaSearchResult(
                id=slug,
                provider=self.name,
                title=title or slug,
                cover_url=self._proxy_cover(raw_cover),
                description="18+ Mature Manhwa" if is_adult else "Manhwa / Webtoon",
                status="Ongoing",
                latest_chapter=latest_chap,
                url=f"{self.base_url}/serie/{slug}/",
                extra={"is_adult": is_adult, "badge": badge_txt or ("18+" if is_adult else "")},
            ))
            if len(results) >= limit:
                break

        return results

    def search(self, query: str, limit: int = 20, rating: str = "all") -> List[MangaSearchResult]:
        parsed = self.parse_url(query)
        if parsed:
            try:
                return [self.get_manga_details(parsed)]
            except Exception:
                pass

        cleaned = query.strip()
        lowered = cleaned.lower()
        mature_cookies = {"toonily-mature": "0" if rating == "sfw" else "1"}
        is_mature_browse = False

        if rating == "adult" and lowered in ("popular", "trending", "latest"):
            url = f"{self.base_url}/webtoon-genre/mature/"
            is_mature_browse = True
            resp = self.session.get(url, cookies=mature_cookies, timeout=15)
        elif lowered in self._QUICK_FILTERS:
            url = f"{self.base_url}{self._QUICK_FILTERS[lowered]}"
            is_mature_browse = lowered in ("mature", "18+", "adult")
            resp = self.session.get(url, cookies=mature_cookies, timeout=15)
        elif lowered.startswith("genre:"):
            genre_slug = re.sub(r"[^a-z0-9-]+", "-", lowered.split(":", 1)[1].strip()).strip("-")
            url = f"{self.base_url}/webtoon-genre/{genre_slug}/"
            is_mature_browse = genre_slug in ("mature", "adult", "smut")
            resp = self.session.get(url, cookies=mature_cookies, timeout=15)
        else:
            resp = self.session.get(
                f"{self.base_url}/",
                params={"s": cleaned, "post_type": "wp-manga"},
                cookies=mature_cookies,
                timeout=15,
            )

        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        results = self._parse_listing_cards(soup, limit=limit * 2, force_adult=is_mature_browse)

        if not is_mature_browse and lowered not in self._QUICK_FILTERS and not lowered.startswith("genre:"):
            q_key = normalize_title_key(cleaned)
            has_close = any(q_key in normalize_title_key(r.title) for r in results)
            if not has_close:
                seen_ids = {r.id for r in results}
                for alt_q in apostrophe_query_variants(cleaned):
                    try:
                        alt_resp = self.session.get(
                            f"{self.base_url}/",
                            params={"s": alt_q, "post_type": "wp-manga"},
                            cookies=mature_cookies,
                            timeout=12,
                        )
                        if alt_resp.ok:
                            alt_cards = self._parse_listing_cards(
                                BeautifulSoup(alt_resp.text, "html.parser"),
                                limit=limit * 2,
                            )
                            for card in alt_cards:
                                if card.id not in seen_ids:
                                    seen_ids.add(card.id)
                                    results.append(card)
                            if any(q_key in normalize_title_key(r.title) for r in results):
                                break
                    except Exception:
                        pass

        if rating == "sfw":
            results = [r for r in results if not r.extra.get("is_adult")]

        return results[:limit]

    def get_manga_details(self, manga_id: str) -> MangaSearchResult:
        parsed = self.parse_url(manga_id)
        slug = parsed if parsed else manga_id.strip("/")
        url = f"{self.base_url}/serie/{slug}/"

        resp = self.session.get(url, cookies={"toonily-mature": "1"}, timeout=15)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")

        h1 = soup.select_one(".post-title h1, h1")
        if h1:
            for badge in h1.select(".manga-title-badges"):
                badge.decompose()
            title = h1.get_text(" ", strip=True)
        else:
            title = slug

        img_el = soup.select_one(".summary_image img")
        raw_cover = ""
        if img_el:
            raw_cover = img_el.get("data-src") or img_el.get("data-lazy-src") or img_el.get("src") or ""

        desc_el = soup.select_one(".summary__content, .description-summary p")
        desc = desc_el.get_text(" ", strip=True) if desc_el else ""

        genres = [g.get_text(strip=True) for g in soup.select(".genres-content a") if g.get_text(strip=True)]
        is_adult = any(g.lower() in ("mature", "adult", "smut", "18+") for g in genres)

        status_el = soup.select_one(".post-status .summary-content")
        status = status_el.get_text(strip=True) if status_el else "Ongoing"
        if "OnGoing" in status:
            status = "Ongoing"

        chaps = soup.select("li.wp-manga-chapter a")
        latest_chap = chaps[0].get_text(strip=True) if chaps else ""

        return MangaSearchResult(
            id=slug,
            provider=self.name,
            title=title,
            cover_url=self._proxy_cover(raw_cover),
            description=desc,
            status=status,
            latest_chapter=latest_chap,
            url=url,
            extra={"is_adult": is_adult, "genres": genres},
        )

    def get_chapters(self, manga_id: str) -> List[ChapterInfo]:
        parsed = self.parse_url(manga_id)
        slug = parsed if parsed else manga_id.strip("/")
        url = f"{self.base_url}/serie/{slug}/"

        resp = self.session.get(url, cookies={"toonily-mature": "1"}, timeout=20)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")

        chap_links = soup.select("li.wp-manga-chapter a")
        if not chap_links:
            # Madara AJAX chapters fallback
            holder = soup.select_one("#manga-chapters-holder")
            internal_id = holder.get("data-id") if holder else None
            if internal_id:
                ajax_resp = self.session.post(
                    f"{self.base_url}/wp-admin/admin-ajax.php",
                    data={"action": "manga_get_chapters", "manga": internal_id},
                    timeout=20,
                )
                if ajax_resp.ok:
                    chap_links = BeautifulSoup(ajax_resp.text, "html.parser").select("li.wp-manga-chapter a")

        chapters: List[ChapterInfo] = []
        seen = set()
        for a in chap_links:
            href = (a.get("href") or "").strip()
            if not href or href == "#":
                continue

            chap_id = href.replace(self.base_url, "").strip("/")
            if chap_id in seen:
                continue
            seen.add(chap_id)

            raw_text = a.get_text(" ", strip=True)
            match = re.search(r"Chapter\s+([0-9]+(?:\.[0-9]+)?)", raw_text, re.IGNORECASE)
            if not match:
                match = re.search(r"chapter-([0-9]+(?:-[0-9]+)?)", chap_id, re.IGNORECASE)
                chap_num = match.group(1).replace("-", ".") if match else "unknown"
            else:
                chap_num = match.group(1)

            chapters.append(ChapterInfo(
                id=chap_id,
                provider=self.name,
                chapter_num=chap_num,
                title=raw_text,
                url=href if href.startswith("http") else f"{self.base_url}/{chap_id}/",
                page_count=None,
            ))

        chapters.sort(key=lambda c: parse_chapter_number(c.chapter_num))
        return chapters

    def get_page_urls(self, chapter_id: str, extra: Optional[Dict[str, Any]] = None) -> List[str]:
        if chapter_id.startswith("http"):
            url = chapter_id
        else:
            url = f"{self.base_url}/{chapter_id.strip('/')}/"

        resp = self.session.get(url, cookies={"toonily-mature": "1"}, timeout=20)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")

        urls: List[str] = []
        for img in soup.select(".reading-content img.wp-manga-chapter-img, .reading-content img"):
            src = (img.get("data-src") or img.get("data-lazy-src") or img.get("src") or "").strip()
            if not src or src.startswith("data:image"):
                continue
            if src.startswith("//"):
                src = "https:" + src
            urls.append(src)
        return urls

    def download_image(self, url: str, output_path: str, referer: Optional[str] = None, max_retries: int = 4) -> bool:
        return super().download_image(url, output_path, referer=referer or f"{self.base_url}/", max_retries=max_retries)
