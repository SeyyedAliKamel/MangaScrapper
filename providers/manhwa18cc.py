import re
import requests
from typing import List, Optional, Dict, Any
from bs4 import BeautifulSoup
from .base import (
    BaseMangaProvider,
    MangaSearchResult,
    ChapterInfo,
    parse_chapter_number,
    normalize_title_key,
    apostrophe_query_variants,
)


class Manhwa18CcProvider(BaseMangaProvider):
    name = "manhwa18cc"
    display_name = "Manhwa18.cc (18+)"
    domains = ["manhwa18.cc"]
    base_url = "https://manhwa18.cc"
    recommended_concurrency = 2

    _QUICK_FILTERS = {
        "popular": "/webtoons",
        "trending": "/webtoons",
        "latest": "/webtoons",
        "18+": "/webtoon-genre/adult",
        "adult": "/webtoon-genre/adult",
        "mature": "/webtoon-genre/mature",
        "romance": "/webtoon-genre/romance",
        "drama": "/webtoon-genre/drama",
        "harem": "/webtoon-genre/harem",
        "ecchi": "/webtoon-genre/ecchi",
        "raw": "/webtoon-genre/raw",
    }

    def _proxy_cover(self, raw_url: str) -> str:
        if not raw_url:
            return ""
        cleaned = raw_url.strip()
        if cleaned.startswith("//"):
            cleaned = "https:" + cleaned
        elif cleaned.startswith("/"):
            cleaned = self.base_url + cleaned
        return f"/api/proxy/image?url={requests.utils.quote(cleaned)}"

    def parse_url(self, url: str) -> Optional[str]:
        match = re.search(r"manhwa18\.cc/webtoon/([^/?#]+)", url, re.IGNORECASE)
        if match:
            return match.group(1).strip("/")
        return None

    def _parse_cards(self, soup: BeautifulSoup, limit: int) -> List[MangaSearchResult]:
        results: List[MangaSearchResult] = []
        seen = set()

        for card in soup.select(".manga-item"):
            title_link = card.select_one(".data h3 a, h3 a")
            if not title_link:
                continue
            href = (title_link.get("href") or "").strip()
            slug = self.parse_url(self.base_url + href if href.startswith("/") else href)
            if not slug or slug in seen:
                continue
            seen.add(slug)

            title = title_link.get_text(" ", strip=True) or title_link.get("title", "") or slug
            img_el = card.select_one(".thumb img, img")
            raw_cover = ""
            if img_el:
                raw_cover = img_el.get("data-src") or img_el.get("src") or ""

            chap_el = card.select_one(".chapter a, .list-chapter a")
            latest_chap = chap_el.get_text(strip=True) if chap_el else ""

            results.append(MangaSearchResult(
                id=slug,
                provider=self.name,
                title=title.strip(),
                cover_url=self._proxy_cover(raw_cover),
                description="18+ Adult Manhwa",
                status="Ongoing",
                latest_chapter=latest_chap,
                url=f"{self.base_url}/webtoon/{slug}",
                extra={"is_adult": True, "badge": "18+"},
            ))
            if len(results) >= limit:
                break

        return results

    def search(self, query: str, limit: int = 20, rating: str = "all") -> List[MangaSearchResult]:
        if rating == "sfw":
            return []

        parsed = self.parse_url(query)
        if parsed:
            try:
                return [self.get_manga_details(parsed)]
            except Exception:
                pass

        cleaned = query.strip()
        lowered = cleaned.lower()

        if lowered in self._QUICK_FILTERS:
            resp = self.session.get(f"{self.base_url}{self._QUICK_FILTERS[lowered]}", timeout=15)
        elif lowered.startswith("genre:"):
            genre_slug = re.sub(r"[^a-z0-9-]+", "-", lowered.split(":", 1)[1].strip()).strip("-")
            resp = self.session.get(f"{self.base_url}/webtoon-genre/{genre_slug}", timeout=15)
        else:
            resp = self.session.get(f"{self.base_url}/search", params={"q": cleaned}, timeout=15)

        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        results = self._parse_cards(soup, limit=limit)

        if lowered not in self._QUICK_FILTERS and not lowered.startswith("genre:"):
            q_key = normalize_title_key(cleaned)
            has_close = any(q_key in normalize_title_key(r.title) for r in results)
            if not has_close:
                seen_ids = {r.id for r in results}
                for alt_q in apostrophe_query_variants(cleaned):
                    try:
                        alt_resp = self.session.get(f"{self.base_url}/search", params={"q": alt_q}, timeout=12)
                        if alt_resp.ok:
                            alt_cards = self._parse_cards(
                                BeautifulSoup(alt_resp.text, "html.parser"),
                                limit=limit,
                            )
                            for card in alt_cards:
                                if card.id not in seen_ids:
                                    seen_ids.add(card.id)
                                    results.append(card)
                            if any(q_key in normalize_title_key(r.title) for r in results):
                                break
                    except Exception:
                        pass

        return results[:limit]

    def get_manga_details(self, manga_id: str) -> MangaSearchResult:
        parsed = self.parse_url(manga_id)
        slug = parsed if parsed else manga_id.strip("/")
        url = f"{self.base_url}/webtoon/{slug}"

        resp = self.session.get(url, timeout=15)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")

        h1 = soup.select_one("h1")
        if h1:
            for badge in h1.select("span"):
                if "18+" in badge.get_text():
                    badge.decompose()
            title = h1.get_text(" ", strip=True)
        else:
            title = slug

        img_el = soup.select_one(".summary_image img, .tab-summary img")
        raw_cover = ""
        if img_el:
            raw_cover = img_el.get("data-src") or img_el.get("src") or ""

        desc_el = soup.select_one(".panel-story-description .dsct, .description-summary p")
        desc = desc_el.get_text(" ", strip=True) if desc_el else ""

        genres = [g.get_text(strip=True) for g in soup.select(".genres-content a, .genre a") if g.get_text(strip=True)]
        chaps = soup.select("a.chapter-name")
        latest_chap = chaps[0].get_text(strip=True) if chaps else ""

        return MangaSearchResult(
            id=slug,
            provider=self.name,
            title=title,
            cover_url=self._proxy_cover(raw_cover),
            description=desc,
            status="Ongoing",
            latest_chapter=latest_chap,
            url=url,
            extra={"is_adult": True, "genres": genres},
        )

    def get_chapters(self, manga_id: str) -> List[ChapterInfo]:
        parsed = self.parse_url(manga_id)
        slug = parsed if parsed else manga_id.strip("/")
        url = f"{self.base_url}/webtoon/{slug}"

        resp = self.session.get(url, timeout=20)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")

        chapters: List[ChapterInfo] = []
        seen = set()
        for a in soup.select("a.chapter-name"):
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
                match = re.search(r"chapter-([0-9]+(?:\.[0-9]+)?)", chap_id, re.IGNORECASE)
            chap_num = match.group(1) if match else "unknown"

            chapters.append(ChapterInfo(
                id=chap_id,
                provider=self.name,
                chapter_num=chap_num,
                title=raw_text,
                url=href if href.startswith("http") else f"{self.base_url}/{chap_id}",
                page_count=None,
            ))

        chapters.sort(key=lambda c: parse_chapter_number(c.chapter_num))
        return chapters

    def get_page_urls(self, chapter_id: str, extra: Optional[Dict[str, Any]] = None) -> List[str]:
        if chapter_id.startswith("http"):
            url = chapter_id
        else:
            url = f"{self.base_url}/{chapter_id.strip('/')}"

        resp = self.session.get(url, timeout=20)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")

        urls: List[str] = []
        for img in soup.select(".read-content img, .reading-content img, #chapter-content img, .page-chapter img"):
            src = (img.get("data-src") or img.get("src") or "").strip()
            if not src or src.startswith("data:image"):
                continue
            if src.startswith("//"):
                src = "https:" + src
            elif src.startswith("/"):
                src = self.base_url + src
            urls.append(src)
        return urls

    def download_image(self, url: str, output_path: str, referer: Optional[str] = None, max_retries: int = 4) -> bool:
        return super().download_image(url, output_path, referer=referer or f"{self.base_url}/", max_retries=max_retries)
