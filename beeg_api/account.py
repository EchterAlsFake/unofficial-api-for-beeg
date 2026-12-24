from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Mapping
from copy import copy
from dataclasses import dataclass, replace
from http.cookiejar import Cookie, CookieJar
from typing import TYPE_CHECKING, Literal
from urllib.parse import quote, unquote, urlencode, urlsplit

from base_api import (
    BaseCore,
    BaseMedia,
    CachePolicy,
    PageInfo,
    ScrapeStream,
    make_iterator_config,
    paginated_stream,
)
from base_api.modules.config import IteratorConfig
from base_api.modules.errors import AccessDeniedError, HTTPStatusError, NetworkError

from beeg_api.modules.consts import video_metadata
from beeg_api.modules.errors import AuthenticationError, NotFound

if TYPE_CHECKING:
    from beeg_api.beeg_api import Video


_SITE = "https://beeg.com"
_AUTH_HOST = "auth.beeg.com"
_STORE_HOST = "store.externulls.com"
_ORIGIN = {"Origin": _SITE}
_PAGE_SIZE = 48
_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9._~+/=-]+")

PageCount = int | Literal["all"]


def _refresh_cookie(cookies: CookieJar | Mapping[str, str]) -> Cookie:
    expires = None
    if isinstance(cookies, CookieJar):
        candidates = (
            cookie
            for cookie in cookies
            if cookie.name == "refreshToken"
            and cookie.domain.lstrip(".") in {_AUTH_HOST, "beeg.com"}
            and cookie.path == "/"
            and not cookie.is_expired()
        )
        selected = next(candidates, None)
        token = selected.value if selected else None
        expires = selected.expires if selected else None
    else:
        token = cookies.get("refreshToken")
    if not isinstance(token, str) or not _TOKEN_PATTERN.fullmatch(token):
        raise AuthenticationError("A valid Beeg refreshToken cookie is required. Sign in on beeg.com first.")
    return Cookie(0, "refreshToken", token, None, False, _AUTH_HOST, False, False, "/", True, True,
                  expires, expires is None, None, None, {"HttpOnly": None})


def _load_browser_cookies(browser: str | None) -> CookieJar:
    try:
        import browser_cookie3
    except ImportError as error:
        raise ImportError("Install unofficial-api-for-beeg[browser] to import browser cookies.") from error

    if browser is None:
        return browser_cookie3.load(domain_name=_AUTH_HOST)
    for loader in browser_cookie3.all_browsers:
        if loader.__name__ == browser.lower():
            return loader(domain_name=_AUTH_HOST)
    raise ValueError(f"Unsupported browser: {browser}")


@dataclass(frozen=True, slots=True)
class FollowedCreator:
    id: int
    name: str
    slug: str
    kind: Literal["human", "productions"]

    @property
    def url(self) -> str:
        return f"{_SITE}/{quote(self.slug, safe='')}"


def creator_slug(url: str) -> str:
    """Validate a public, single-tag Beeg profile URL."""
    parts = urlsplit(url)
    slug = unquote(parts.path.removesuffix("/").removeprefix("/"))
    if (parts.scheme not in {"https", "http"} or parts.netloc.lower() not in {"beeg.com", "www.beeg.com"}
            or not re.fullmatch(r"[\w.-]+", slug) or slug in {".", ".."} or slug.lstrip("-").isdecimal()
            or slug.casefold() in {"saved", "following", "liked", "later", "clipped", "index", "account",
                                  "login", "video", "search", "tags", "playlists", "settings"}
            or re.fullmatch(r"playlist[0-9]+", slug, re.IGNORECASE)):
        raise ValueError("Expected a Beeg creator URL.")
    return slug


def _tag_fields(row: dict) -> dict:
    tag_id, name, slug = row["id"], row["tg_name"], row["tg_slug"]
    if (type(tag_id) is not int or tag_id < 1 or not isinstance(name, str) or not name.strip()
            or not isinstance(slug, str) or not slug.strip() or slug in {".", ".."}):
        raise ValueError("Invalid Beeg tag")
    return {"id": tag_id, "name": name, "slug": slug}


@dataclass(slots=True, kw_only=True, repr=False)
class Creator(BaseMedia):
    id: int
    name: str
    slug: str
    kind: Literal["human", "productions"] | None = None

    @classmethod
    async def from_url(cls, core: BaseCore, url: str) -> Creator:
        slug = creator_slug(url)
        content = await core.fetch_text(f"https://{_STORE_HOST}/tag?{urlencode({'slug': slug.lower()})}")
        try:
            values = _tag_fields(json.loads(content))
        except (KeyError, TypeError, ValueError) as error:
            raise NotFound("Beeg did not return a creator profile.") from error
        return cls(core=core, url=f"{_SITE}/{quote(values['slug'], safe='')}", **values)

    def videos(
        self, pages: PageCount = 1, iterator_config: IteratorConfig | None = None, *, start_page: int = 1,
    ) -> ScrapeStream[Video]:
        return creator_videos(self.core, self.slug, pages, iterator_config, start_page)


def creator_videos(
    core: BaseCore, slug: str, pages: PageCount, iterator_config: IteratorConfig | None, start_page: int,
) -> ScrapeStream[Video]:
    path = "tag/videos/" + quote(slug.lower(), safe="")
    return _video_stream(core, core, path, pages, iterator_config, start_page)


@dataclass(slots=True, kw_only=True, repr=False)
class SavedCollection(BaseMedia):
    """A tag chosen when saving videos on Beeg. A video can have several tags."""

    id: int
    name: str
    slug: str

    def videos(
        self, pages: PageCount = 1, iterator_config: IteratorConfig | None = None, *, start_page: int = 1,
    ) -> ScrapeStream[Video]:
        return self.core.account._videos("saves/videos", pages, iterator_config, start_page, with_tag=self.slug.lower())


class _AccountPages:
    """Supply authenticated page requests to the shared pagination helper."""

    def __init__(self, account: Account) -> None:
        self.account = account
        self.configuration = account._core.configuration

    async def fetch_text(self, url: str, *, method: str) -> str:
        return await self.account._fetch_store(url, method=method)


def _creator_rows(content: str) -> list[dict]:
    try:
        groups = json.loads(content)
        creators = []
        # "other" contains followed topics, not performers or studios.
        for kind in ("human", "productions"):
            if not isinstance(groups[kind], list):
                raise TypeError("Expected an array of creators")
            for row in groups[kind]:
                tag = _tag_fields(row)
                creators.append(dict(tag, kind=kind, url=f"{_SITE}/{quote(tag['slug'], safe='')}"))
        return creators
    except (KeyError, TypeError, ValueError) as error:
        raise NetworkError("Beeg returned an invalid followed-creator listing.") from error


def _collection_rows(content: str) -> list[dict]:
    try:
        tags = json.loads(content)
        if not isinstance(tags, list):
            raise TypeError("Expected an array of saved tags")
        return [dict(tag, url=f"{_SITE}/saved/{quote(tag['slug'], safe='')}") for tag in map(_tag_fields, tags)]
    except (KeyError, TypeError, ValueError) as error:
        raise NetworkError("Beeg returned an invalid saved-tag listing.") from error


def _video_rows(content: str) -> list[dict]:
    try:
        rows = json.loads(content)
        if not isinstance(rows, list):
            raise TypeError("Expected an array of videos")
        videos = []
        for row in rows:
            file_id = row["file"]["id"]
            if type(file_id) is not int or file_id < 1:
                raise ValueError("Invalid video file ID")
            fields = {"url": f"{_SITE}/-0{file_id}", "key": str(file_id)}
            file = row["file"]
            records = file.get("data") or []
            if records and isinstance(records[0], dict) and records[0].get("cd_value"):
                fields["title"] = records[0]["cd_value"]
            if file.get("fl_duration") is not None:
                fields["duration"] = file["fl_duration"]
            if records and isinstance(records[0], dict) and records[0].get("id") is not None:
                fields["video_id"] = records[0]["id"]
            fields.update(video_metadata(row, str(file_id)))
            videos.append(fields)
        return videos
    except (KeyError, TypeError, ValueError) as error:
        raise NetworkError("Beeg returned an invalid video listing.") from error


def _config(options: IteratorConfig | None) -> IteratorConfig:
    options = options or make_iterator_config(load_specific_sources=(), extract_in_thread=False)
    return replace(options, _page_request_method="GET", _item_url_key="url")


def _video_stream(
    page_core: BaseCore | _AccountPages, video_core: BaseCore, path: str, pages: PageCount,
    iterator_config: IteratorConfig | None, start_page: int, **filters: str,
) -> ScrapeStream[Video]:
    from beeg_api.beeg_api import Video

    def page_url(page: int) -> str:
        query = urlencode({**filters, "limit": _PAGE_SIZE, "offset": (page - 1) * _PAGE_SIZE})
        return f"https://{_STORE_HOST}/{path}?{query}"

    def video_for_row(*, core, **fields) -> Video:
        return Video(core=video_core, **fields)

    return paginated_stream(
        core=page_core, constructor=video_for_row, page_url=page_url, item_extractor=_video_rows,
        pages=pages, start_page=start_page, iterator_config=_config(iterator_config),
        page_info=lambda _content, _page, rows: PageInfo(terminal=len(rows) < _PAGE_SIZE),
    )


class Account:
    """A read-only Beeg account session with automatic access-token renewal."""

    def __init__(self, core: BaseCore, cookies: CookieJar | Mapping[str, str]) -> None:
        self._core = core
        self._cookie: Cookie | None = _refresh_cookie(cookies)
        self._access_token: str | None = None
        self._refresh_lock = asyncio.Lock()

    async def verify_session(self) -> None:
        """Check the current session against the authenticated store."""
        _creator_rows(await self._fetch_store(f"https://{_STORE_HOST}/follow"))

    def copy_session_cookies(self) -> CookieJar:
        """Copy the current refresh cookie without exposing the short-lived bearer."""
        jar = CookieJar()
        if self._cookie is not None and not self._cookie.is_expired():
            jar.set_cookie(copy(self._cookie))
        return jar

    def clear_session(self) -> None:
        """Forget local session credentials without signing the browser out."""
        self._cookie = None
        self._access_token = None

    async def _refresh(self, previous_token: str | None = None) -> str:
        async with self._refresh_lock:
            if self._cookie is None:
                raise AuthenticationError("The Beeg session was cleared.")
            if self._cookie.is_expired():
                raise AuthenticationError("The Beeg session expired. Sign in again.")
            if self._access_token is not None and self._access_token != previous_token:
                return self._access_token

            # BaseCore's cookie jar is shared by its requests. Use an isolated
            # core for the refresh response, which sets a rotated cookie.
            config = copy(self._core.configuration)
            config.cookies = None
            clone = getattr(self._core, "clone_for_retry", None)
            async with (clone(config) if clone else BaseCore(configuration=config)) as auth_core:
                try:
                    response = await auth_core.request(
                        f"https://{_AUTH_HOST}/refresh/",
                        method="POST",
                        headers=_ORIGIN,
                        cookies={"refreshToken": self._cookie.value},
                        allow_redirects=False,
                    )
                except AccessDeniedError as error:
                    raise AuthenticationError("Beeg rejected the session. Sign in on beeg.com again.") from error
                except HTTPStatusError as error:
                    if error.status_code == 400:
                        raise AuthenticationError("Beeg rejected the session. Sign in on beeg.com again.") from error
                    raise

                try:
                    token = response.json()["token"]
                    if not isinstance(token, str) or not _TOKEN_PATTERN.fullmatch(token):
                        raise ValueError("Invalid access token")
                except (KeyError, TypeError, ValueError) as error:
                    raise NetworkError("Beeg returned an invalid login response.") from error

                if self._cookie is None:
                    raise AuthenticationError("The Beeg session was cleared.")
                if response.cookies.get("refreshToken"):
                    # curl's response cookies lack expiry metadata. The isolated
                    # session jar retains the server's full Set-Cookie scope.
                    self._cookie = _refresh_cookie(auth_core.session.cookies.jar)
                self._access_token = token
                return token

    async def _fetch_store(self, url: str, *, method: str = "GET") -> str:
        parsed = urlsplit(url)
        if parsed.scheme != "https" or parsed.netloc != _STORE_HOST or method != "GET":
            raise ValueError("Account requests require a Beeg store HTTPS GET endpoint.")

        async def fetch(token: str) -> str:
            return await self._core.fetch_text(
                url,
                headers={**_ORIGIN, "Authorization": f"Bearer {token}"},
                cache_policy=CachePolicy.BYPASS,
                allow_redirects=False,
            )

        token = self._access_token or await self._refresh()
        try:
            return await fetch(token)
        except AccessDeniedError:
            token = await self._refresh(previous_token=token)
        try:
            return await fetch(token)
        except AccessDeniedError as error:
            raise AuthenticationError("Beeg denied access to the account library.") from error

    def _videos(
        self, path: str, pages: PageCount, iterator_config: IteratorConfig | None, start_page: int, **filters: str,
    ) -> ScrapeStream[Video]:
        return _video_stream(_AccountPages(self), self._core, path, pages, iterator_config, start_page, **filters)

    def get_saved_videos(
        self, pages: PageCount = 1, iterator_config: IteratorConfig | None = None, *, start_page: int = 1,
    ) -> ScrapeStream[Video]:
        return self._videos("saves/videos", pages, iterator_config, start_page)

    def get_liked_videos(
        self, pages: PageCount = 1, iterator_config: IteratorConfig | None = None, *, start_page: int = 1,
    ) -> ScrapeStream[Video]:
        return self._videos("bookmarks/liked/videos", pages, iterator_config, start_page)

    def get_watch_later_videos(
        self, pages: PageCount = 1, iterator_config: IteratorConfig | None = None, *, start_page: int = 1,
    ) -> ScrapeStream[Video]:
        return self._videos("bookmarks/checklater/videos", pages, iterator_config, start_page)

    def get_following_videos(
        self, pages: PageCount = 1, iterator_config: IteratorConfig | None = None, *, start_page: int = 1,
    ) -> ScrapeStream[Video]:
        return self._videos("facts/follow", pages, iterator_config, start_page)

    async def get_followed_creators(self) -> list[FollowedCreator]:
        """Return the performers and studios the account follows."""
        content = await self._fetch_store(f"https://{_STORE_HOST}/follow")
        return [FollowedCreator(row["id"], row["name"], row["slug"], row["kind"]) for row in _creator_rows(content)]

    def _directory(self, path, constructor, extractor, pages, iterator_config, start_page):
        # Both endpoints return their full directory in one response.
        return paginated_stream(
            core=_AccountPages(self), constructor=constructor, item_extractor=extractor,
            page_url=lambda _page: f"https://{_STORE_HOST}/{path}",
            page_info=lambda *_: PageInfo(terminal=True), verify_first=True,
            pages=pages, start_page=start_page, iterator_config=_config(iterator_config),
        )

    def get_subscriptions(
        self, pages: PageCount = 1, iterator_config: IteratorConfig | None = None, *, start_page: int = 1,
    ) -> ScrapeStream[Creator]:
        """Browse followed performers and studios, each with a public video feed."""
        def creator_for_row(*, core, **fields):
            return Creator(core=self._core, **fields)

        return self._directory("follow", creator_for_row, _creator_rows, pages, iterator_config, start_page)

    def get_collections(
        self, pages: PageCount = 1, iterator_config: IteratorConfig | None = None, *, start_page: int = 1,
    ) -> ScrapeStream[SavedCollection]:
        """Browse the tags used to group saved videos."""
        return self._directory("saves/tags", SavedCollection, _collection_rows, pages, iterator_config, start_page)
