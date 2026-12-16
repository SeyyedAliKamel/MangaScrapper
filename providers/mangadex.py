import re
import requests
from typing import List, Optional, Dict, Any
from .base import BaseMangaProvider, MangaSearchResult, ChapterInfo, parse_chapter_number
from core.comick_meta import get_comick_metadata

class MangaDexProvider(BaseMangaProvider):
    name = "mangadex"
    display_name = "MangaDex"
    domains = ["mangadex.org", "api.mangadex.org"]
    API_USER_AGENT = "MangaScrapper/2.5 (https://github.com/MangaScrapper)"

    UUID_REGEX = re.compile(
        r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
        re.IGNORECASE
    )

    def __init__(self):
        super().__init__()
        # MangaDex rejects/challenges spoofed browser User-Agents on api.mangadex.org
        # and uploads.mangadex.org; its API policy requires an app-identifying User-Agent.
        self.session.headers["User-Agent"] = self.API_USER_AGENT

    def _parse_json_response(self, resp: requests.Response) -> Dict[str, Any]:
        resp.raise_for_status()
        content_type = resp.headers.get("content-type", "").lower()
        if "json" not in content_type and resp.text.lstrip().startswith("<"):
            raise RuntimeError(
                "MangaDex returned an HTML verification page instead of API JSON."
            )
        return resp.json()

    def parse_url(self, url: str) -> Optional[str]:
        match = self.UUID_REGEX.search(url)
        if match:
            return match.group(0).lower()
        return None

    def _extract_cover_url(self, manga_id: str, relationships: List[Dict[str, Any]]) -> str:
        for rel in relationships:
            if rel.get("type") == "cover_art":
                filename = rel.get("attributes", {}).get("fileName")
                if filename:
                    raw_url = f"https://uploads.mangadex.org/covers/{manga_id}/{filename}.256.jpg"
                    return f"/api/proxy/image?url={requests.utils.quote(raw_url)}"
        return ""

    def _extract_title(self, attributes: Dict[str, Any]) -> str:
        titles = attributes.get("title", {})
        if isinstance(titles, dict):
            # Prefer 'en' or first available
            if "en" in titles:
                return titles["en"]
            for v in titles.values():
                if v:
                    return v
        alt_titles = attributes.get("altTitles", [])
        for alt in alt_titles:
            if isinstance(alt, dict) and "en" in alt:
                return alt["en"]
        return "Unknown Title"

    def search(self, query: str, limit: int = 20) -> List[MangaSearchResult]:
        # If query is a UUID or MangaDex URL, resolve directly
        parsed_id = self.parse_url(query)
        if parsed_id:
            try:
                details = self.get_manga_details(parsed_id)
                return [details]
            except Exception:
                pass

        url = "https://api.mangadex.org/manga"
        params = {
            "title": query,
            "limit": min(limit, 25),
            "includes[]": ["cover_art"],
            "order[relevance]": "desc",
            "contentRating[]": ["safe", "suggestive", "erotica"],
        }
        resp = self.session.get(url, params=params, timeout=15)
        data = self._parse_json_response(resp).get("data", [])

        results = []
        for item in data:
            m_id = item["id"]
            attrs = item.get("attributes", {})
            title = self._extract_title(attrs)
            cover = self._extract_cover_url(m_id, item.get("relationships", []))

            desc_dict = attrs.get("description", {})
            desc = desc_dict.get("en", "") if isinstance(desc_dict, dict) else ""
            if not desc and isinstance(desc_dict, dict) and desc_dict:
                desc = next(iter(desc_dict.values()), "")
            status = attrs.get("status", "")
            last_chap = attrs.get("lastChapter", "")

            # Only fall back to Comick metadata if MangaDex lacks cover or description
            meta = get_comick_metadata(title) if (title and (not cover or not desc)) else None
            if not cover and meta and meta.get("cover_url"):
                cover = meta["cover_url"]
            if not desc and meta:
                desc = meta.get("desc") or ""
            desc = str(desc or "")

            status = status or (meta.get("status") if meta else "")
            last_chap = last_chap or (f"{meta['last_chapter']} Chapters" if (meta and meta.get("last_chapter")) else "")

            results.append(MangaSearchResult(
                id=m_id,
                provider=self.name,
                title=title,
                cover_url=cover,
                description=desc[:300] + ("..." if len(desc) > 300 else ""),
                status=status,
                latest_chapter=last_chap,
                url=f"https://mangadex.org/title/{m_id}",
            ))
        return results

    def get_manga_details(self, manga_id: str) -> MangaSearchResult:
        # Extract UUID if full URL passed
        parsed = self.parse_url(manga_id)
        actual_id = parsed if parsed else manga_id

        url = f"https://api.mangadex.org/manga/{actual_id}"
        resp = self.session.get(url, params={"includes[]": ["cover_art"]}, timeout=15)
        item = self._parse_json_response(resp).get("data", {})

        attrs = item.get("attributes", {})
        title = self._extract_title(attrs)
        cover = self._extract_cover_url(actual_id, item.get("relationships", []))

        desc_dict = attrs.get("description", {})
        desc = desc_dict.get("en", "") if isinstance(desc_dict, dict) else ""
        if not desc and isinstance(desc_dict, dict) and desc_dict:
            desc = next(iter(desc_dict.values()), "")
        status = attrs.get("status", "")
        last_chap = attrs.get("lastChapter", "")

        meta = get_comick_metadata(title) if (title and (not cover or not desc or not last_chap)) else None
        if not cover and meta and meta.get("cover_url"):
            cover = meta["cover_url"]
        if not desc and meta:
            desc = meta.get("desc") or ""
        desc = str(desc or "")

        status = status or (meta.get("status") if meta else "")
        last_chap = last_chap or (f"{meta['last_chapter']} Chapters" if (meta and meta.get("last_chapter")) else "")

        return MangaSearchResult(
            id=actual_id,
            provider=self.name,
            title=title,
            cover_url=cover,
            description=desc,
            status=status,
            latest_chapter=last_chap,
            url=f"https://mangadex.org/title/{actual_id}",
        )

    def get_chapters(self, manga_id: str) -> List[ChapterInfo]:
        parsed = self.parse_url(manga_id)
        actual_id = parsed if parsed else manga_id

        chapters = []
        limit = 100
        offset = 0

        while True:
            feed_url = (
                f"https://api.mangadex.org/manga/{actual_id}/feed"
                f"?translatedLanguage[]=en&limit={limit}&offset={offset}"
                f"&contentRating[]=safe&contentRating[]=suggestive"
                f"&contentRating[]=erotica&contentRating[]=pornographic"
                f"&order[chapter]=asc"
            )
            resp = self.session.get(feed_url, timeout=20)
            data = self._parse_json_response(resp)

            batch = data.get("data", [])
            chapters.extend(batch)

            total = data.get("total", len(chapters))
            offset += limit
            if offset >= total or not batch:
                break

        # Deduplicate chapters by chapter number, preferring chapters with actual pages
        seen_chaps: Dict[str, Dict[str, Any]] = {}
        for chap in chapters:
            chap_num = chap.get("attributes", {}).get("chapter") or "unknown"
            pages = chap.get("attributes", {}).get("pages") or 0
            is_external = bool(chap.get("attributes", {}).get("externalUrl"))

            if chap_num not in seen_chaps:
                seen_chaps[chap_num] = chap
            else:
                existing = seen_chaps[chap_num]
                existing_pages = existing.get("attributes", {}).get("pages") or 0
                existing_ext = bool(existing.get("attributes", {}).get("externalUrl"))
                
                # Replace if existing has 0 pages or is external, and this one has pages
                if (existing_pages == 0 or existing_ext) and pages > 0:
                    seen_chaps[chap_num] = chap

        result_chapters = []
        for chap_num, chap in seen_chaps.items():
            attrs = chap.get("attributes", {})
            title = attrs.get("title") or ""
            pages = attrs.get("pages")
            vol = attrs.get("volume") or ""
            result_chapters.append(ChapterInfo(
                id=chap["id"],
                provider=self.name,
                chapter_num=chap_num,
                title=title,
                volume=vol,
                url=f"https://mangadex.org/chapter/{chap['id']}",
                page_count=pages,
            ))

        result_chapters.sort(key=lambda c: parse_chapter_number(c.chapter_num))
        return result_chapters

    def get_page_urls(self, chapter_id: str, extra: Optional[Dict[str, Any]] = None) -> List[str]:
        server_resp = self.session.get(f"https://api.mangadex.org/at-home/server/{chapter_id}", timeout=20)
        server = self._parse_json_response(server_resp)

        base_url = server.get("baseUrl", "")
        chapter_data = server.get("chapter", {})
        chapter_hash = chapter_data.get("hash", "")
        filenames = chapter_data.get("data") or []
        quality = "data"
        if not filenames and chapter_data.get("dataSaver"):
            filenames = chapter_data["dataSaver"]
            quality = "data-saver"

        if not base_url or not chapter_hash or not filenames:
            return []

        return [f"{base_url}/{quality}/{chapter_hash}/{fname}" for fname in filenames]


class MangaDexManhwaProvider(MangaDexProvider):
    """Korean Manhwa (SFW & 18+ Erotica/Pornographic) view over MangaDex."""
    name = "mangadex_manhwa"
    display_name = "MangaDex (Manhwa)"
    domains = []

    def search(self, query: str, limit: int = 20, rating: str = "all") -> List[MangaSearchResult]:
        parsed_id = self.parse_url(query)
        if parsed_id:
            try:
                details = self.get_manga_details(parsed_id)
                details.provider = self.name
                return [details]
            except Exception:
                pass

        cleaned = query.strip()
        lowered = cleaned.lower()

        if rating == "adult" or lowered in ("mature", "18+", "adult"):
            ratings = ["erotica", "pornographic"]
        elif rating == "sfw":
            ratings = ["safe", "suggestive"]
        else:
            ratings = ["safe", "suggestive", "erotica", "pornographic"]

        params: Dict[str, Any] = {
            "limit": min(limit, 25),
            "includes[]": ["cover_art"],
            "originalLanguage[]": ["ko"],
            "availableTranslatedLanguage[]": ["en"],
            "contentRating[]": ratings,
        }

        if lowered in ("popular", "trending", "mature", "18+", "adult"):
            params["order[followedCount]"] = "desc"
        elif lowered == "latest":
            params["order[latestUploadedChapter]"] = "desc"
        elif lowered in ("romance", "action", "fantasy", "drama", "ecchi", "harem") or lowered.startswith("genre:"):
            # Fallback to keyword query for tag/genre pills
            tag_q = lowered.split(":", 1)[1].strip() if lowered.startswith("genre:") else cleaned
            params["title"] = tag_q
            params["order[followedCount]"] = "desc"
        else:
            params["title"] = cleaned
            params["order[relevance]"] = "desc"

        resp = self.session.get("https://api.mangadex.org/manga", params=params, timeout=15)
        data = self._parse_json_response(resp).get("data", [])

        results = []
        for item in data:
            m_id = item["id"]
            attrs = item.get("attributes", {})
            title = self._extract_title(attrs)
            cover = self._extract_cover_url(m_id, item.get("relationships", []))

            desc_dict = attrs.get("description", {})
            desc = desc_dict.get("en", "") if isinstance(desc_dict, dict) else ""
            if not desc and isinstance(desc_dict, dict) and desc_dict:
                desc = next(iter(desc_dict.values()), "")
            desc = str(desc or "")

            content_rating = attrs.get("contentRating", "safe")
            is_adult = content_rating in ("erotica", "pornographic")
            status = attrs.get("status", "")
            last_chap = attrs.get("lastChapter", "")

            results.append(MangaSearchResult(
                id=m_id,
                provider=self.name,
                title=title,
                cover_url=cover,
                description=desc[:300] + ("..." if len(desc) > 300 else ""),
                status=status,
                latest_chapter=last_chap,
                url=f"https://mangadex.org/title/{m_id}",
                extra={"is_adult": is_adult, "content_rating": content_rating},
            ))
        return results
