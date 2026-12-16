from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import List, Optional, Dict, Any
import random
import threading
import time
import requests
import os

# Signalled when the application is shutting down so retry sleeps abort promptly
SHUTDOWN_EVENT = threading.Event()


def interruptible_sleep(seconds: float) -> bool:
    """Sleep up to ``seconds``, returning True if aborted by application shutdown."""
    if seconds <= 0:
        return SHUTDOWN_EVENT.is_set()
    return SHUTDOWN_EVENT.wait(timeout=seconds)

@dataclass
class MangaSearchResult:
    id: str
    provider: str
    title: str
    cover_url: str = ""
    description: str = ""
    status: str = ""
    latest_chapter: str = ""
    url: str = ""
    extra: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "provider": self.provider,
            "title": self.title,
            "cover_url": self.cover_url,
            "description": self.description,
            "status": self.status,
            "latest_chapter": self.latest_chapter,
            "url": self.url,
            "extra": self.extra,
        }

@dataclass
class ChapterInfo:
    id: str
    provider: str
    chapter_num: str
    title: str = ""
    volume: str = ""
    url: str = ""
    page_count: Optional[int] = None
    extra: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "provider": self.provider,
            "chapter_num": self.chapter_num,
            "title": self.title,
            "volume": self.volume,
            "url": self.url,
            "page_count": self.page_count,
            "extra": self.extra,
        }


def parse_chapter_number(chap_str: Any) -> float:
    """Parse chapter number to float for proper numerical sorting."""
    if chap_str is None:
        return 999999.0
    s = str(chap_str).strip()
    try:
        return float(s)
    except (ValueError, TypeError):
        pass
    # Try finding first float in string e.g. "ch. 12.5"
    import re
    match = re.search(r"(\d+(\.\d+)?)", s)
    if match:
        try:
            return float(match.group(1))
        except (ValueError, TypeError):
            pass
    return 999999.0


def normalize_title_key(text: str) -> str:
    """Lowercase title/query with apostrophes collapsed and punctuation stripped."""
    import re
    no_apos = re.sub(r"['’`]", "", (text or "").lower())
    return re.sub(r"[^\w\s]", " ", no_apos).strip()


def apostrophe_query_variants(query: str) -> List[str]:
    """
    Generate fallback search queries when sites store curly apostrophes (’)
    or fail on missing apostrophes (e.g. "No Man's Land" / "No Mans Land").
    """
    import re
    variants: List[str] = []
    cleaned = (query or "").strip()
    if "'" in cleaned:
        curly = cleaned.replace("'", "’")
        if curly not in variants:
            variants.append(curly)

    words = cleaned.split()
    if len(words) >= 2:
        # Longest prefix before any word containing an apostrophe or possessive-like trailing 's'
        prefix_words = []
        for idx, w in enumerate(words):
            if "'" in w or "’" in w or (0 < idx < len(words) - 1 and len(w) > 2 and w.lower().endswith("s")):
                # Include stem if it was e.g. "Man's" -> "Man"
                stem = re.sub(r"(?:['’]s?|s)$", "", w, flags=re.IGNORECASE)
                if stem and len(stem) >= 2:
                    prefix_words.append(stem)
                break
            prefix_words.append(w)
        prefix = " ".join(prefix_words).strip()
        if prefix and prefix.lower() != cleaned.lower() and prefix not in variants:
            variants.append(prefix)

    return variants


class BaseMangaProvider(ABC):
    name: str = "base"
    display_name: str = "Base Provider"
    domains: List[str] = []
    recommended_concurrency: int = 4

    _TRANSIENT_STATUSES = {429, 500, 502, 503, 504, 520, 521, 522, 524}

    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            )
        })
        self._thread_local = threading.local()

    def _get_worker_session(self) -> requests.Session:
        """Return a thread-local Session cloned from self.session headers/cookies."""
        sess = getattr(self._thread_local, "session", None)
        if sess is None:
            sess = requests.Session()
            sess.headers.update(self.session.headers)
            sess.cookies.update(self.session.cookies)
            self._thread_local.session = sess
        return sess

    def can_handle_url(self, url: str) -> bool:
        lowered = url.lower()
        return any(domain in lowered for domain in self.domains)

    @abstractmethod
    def parse_url(self, url: str) -> Optional[str]:
        """Extract manga ID or slug from a URL."""
        pass

    @abstractmethod
    def search(self, query: str, limit: int = 20) -> List[MangaSearchResult]:
        """Search for manga by title or keyword."""
        pass

    @abstractmethod
    def get_manga_details(self, manga_id: str) -> MangaSearchResult:
        """Fetch details for a given manga."""
        pass

    @abstractmethod
    def get_chapters(self, manga_id: str) -> List[ChapterInfo]:
        """Fetch all chapters for a manga in ascending order."""
        pass

    @abstractmethod
    def get_page_urls(self, chapter_id: str, extra: Optional[Dict[str, Any]] = None) -> List[str]:
        """Fetch image URLs for a chapter."""
        pass

    def download_image(self, url: str, output_path: str, referer: Optional[str] = None, max_retries: int = 4) -> bool:
        """Download an image to output_path with thread-safe sessions and exponential backoff retries."""
        headers = {}
        if referer:
            headers["Referer"] = referer

        sess = self._get_worker_session()
        last_exc: Optional[Exception] = None

        for attempt in range(max_retries):
            if SHUTDOWN_EVENT.is_set():
                raise InterruptedError("Download aborted during shutdown")
            try:
                resp = sess.get(url, headers=headers, timeout=30)
                if resp.status_code in self._TRANSIENT_STATUSES:
                    last_exc = requests.HTTPError(
                        f"{resp.status_code} Server Error for url: {url}",
                        response=resp,
                    )
                    if attempt < max_retries - 1:
                        retry_after = resp.headers.get("Retry-After")
                        delay = float(retry_after) if (retry_after and retry_after.isdigit()) else (0.55 * (2 ** attempt) + random.uniform(0.05, 0.35))
                        if interruptible_sleep(min(delay, 8.0)):
                            raise InterruptedError("Download aborted during shutdown")
                        continue
                    resp.raise_for_status()

                resp.raise_for_status()
                content_type = resp.headers.get("content-type", "").lower()
                if "text/html" in content_type or not resp.content:
                    last_exc = ValueError(f"Invalid image response ({content_type or 'empty'}) for {url}")
                    if attempt < max_retries - 1:
                        if interruptible_sleep(0.55 * (2 ** attempt)):
                            raise InterruptedError("Download aborted during shutdown")
                        continue
                    raise last_exc

                os.makedirs(os.path.dirname(output_path), exist_ok=True)
                with open(output_path, "wb") as f:
                    f.write(resp.content)
                return True
            except requests.RequestException as exc:
                last_exc = exc
                status = getattr(getattr(exc, "response", None), "status_code", None)
                if attempt < max_retries - 1 and (status is None or status in self._TRANSIENT_STATUSES):
                    if interruptible_sleep(0.55 * (2 ** attempt) + random.uniform(0.05, 0.35)):
                        raise InterruptedError("Download aborted during shutdown")
                    continue
                raise

        if last_exc:
            raise last_exc
        return False
