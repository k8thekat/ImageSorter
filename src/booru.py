"""Copyright (C) 2026 Katelynn Cadwallader.

This file is part of ImageSorter.

ImageSorter is free software; you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation; either version 3, or (at your option)
any later version.

ImageSorter is distributed in the hope that it will be useful, but WITHOUT
ANY WARRANTY; without even the implied warranty of MERCHANTABILITY
or FITNESS FOR A PARTICULAR PURPOSE.  See the GNU General Public
License for more details.

You should have received a copy of the GNU General Public License
along with ImageSorter; see the file COPYING.  If not, write to the Free
Software Foundation, 51 Franklin Street - Fifth Floor, Boston, MA
02110-1301, USA.
"""

from __future__ import annotations

import io
import json
import logging
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, ClassVar, Optional
from urllib.parse import urlparse

import requests
from PIL import Image, ImageChops, ImageStat, UnidentifiedImageError

__all__ = ("BooruMatch", "BooruSearch")


@dataclass
class BooruMatch:
    """The best IQDB match for an image on Danbooru or AIBooru."""

    site: str
    "The site the match is on, `danbooru` or `aibooru`."
    post_id: int
    "The post ID on that site."
    score: float
    "The IQDB similarity score, from 0 to 100."
    width: int
    "The width of the post's original file."
    height: int
    "The height of the post's original file."
    file_url: Optional[str]
    "The URL of the post's original file, `None` when the site hides the file from our account."

    @property
    def pixels(self) -> int:
        """The pixel count of the post's original file."""
        return self.width * self.height

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BooruMatch:
        """Build a :class:`BooruMatch` from the dict :meth:`BooruSearch.save` wrote to the cache file."""
        return cls(**data)


class BooruSearch:
    """Reverse image search on Danbooru and AIBooru, with the results remembered per image hash.

    .. code-block:: python

        booru = BooruSearch(logins={"danbooru": ("username", "api_key")}, cache_file=Path("boorudatabase.json"))
        matches = booru.lookup(image=Path("picture.png"), image_hash="b7abe0e9...")

    - Searches each site we have a login for, `delay` seconds apart per site.
    - Remembers each result in `cache_file`. An image is only searched once.
    - Downloads a match's original file and checks it is the same picture as ours.

    AIBooru runs Danbooru's own code, and this client works with the two sites.

    Parameters
    ----------
    logins : :class:`dict[str, tuple[str, str]]`
        The `(username, api_key)` for each site to search, keyed by `danbooru` or `aibooru`.
        - The API key needs the `iqdb_queries:create` and `iqdb_queries:show` permissions.
    cache_file : :class:`Path`
        The JSON file the search results are remembered in.
    min_score : :class:`float`, optional
        The IQDB similarity score a result needs to count as a match, by default 85.0.
    delay : :class:`float`, optional
        The seconds between two requests to the same site, by default 2.0.

    """

    SITES: ClassVar[dict[str, str]] = {"danbooru": "https://danbooru.donmai.us", "aibooru": "https://aibooru.online"}
    USER_AGENT: ClassVar[str] = "ImageSorter"
    # The size of the copy we upload. IQDB only compares small thumbnails, a full file is wasted upload.
    SEARCH_SIZE: ClassVar[tuple[int, int]] = (512, 512)
    # The mean pixel difference (0-255) two pictures can have and still count as the same picture.
    # Measured on 15 Danbooru matches: the same picture scored 0.24 to 0.62, a different one scored 13.
    SAME_PICTURE_DIFFERENCE: ClassVar[float] = 2.0

    def __init__(  # noqa: D107
        self,
        *,
        logins: dict[str, tuple[str, str]],
        cache_file: Path,
        min_score: float = 85.0,
        delay: float = 2.0,
    ) -> None:
        self._logger: logging.Logger = logging.getLogger()
        self._logins: dict[str, tuple[str, str]] = logins
        self._cache_file: Path = cache_file
        self._min_score: float = min_score
        self._delay: float = delay

        self._session: requests.Session = requests.Session()
        self._session.headers["User-Agent"] = self.USER_AGENT
        # {"<sha256>": {"danbooru": {...BooruMatch} or None, "aibooru": None}}
        self._cache: dict[str, dict[str, Optional[dict[str, Any]]]] = {}
        self._last_request: dict[str, float] = {}
        self._unsaved: int = 0
        self._load()

    @property
    def sites(self) -> tuple[str, ...]:
        """The sites we have a login for, `danbooru` and or `aibooru`."""
        return tuple(self._logins)

    def has_match(self, *, image_hash: str) -> bool:
        """Check the remembered results for a match on any site, without searching.

        Parameters
        ----------
        image_hash : :class:`str`
            The sha256 of the image.

        Returns
        -------
        :class:`bool`
            If a site had a match for the image the last time we searched or not.

        """
        return any(entry is not None for entry in self._cache.get(image_hash, {}).values())

    def _load(self) -> None:
        if self._cache_file.exists() is False:
            return
        try:
            with self._cache_file.open(encoding="utf-8") as file:
                self._cache = json.load(file)
        except (OSError, json.JSONDecodeError) as e:
            self._logger.exception("We encountered an error loading %s, starting with no booru results.", self._cache_file.name, exc_info=e)

    def save(self) -> None:
        """Write the remembered search results to `cache_file`."""
        try:
            with self._cache_file.open("w", encoding="utf-8") as file:
                json.dump(self._cache, file, indent=1)
        except OSError as e:
            self._logger.exception("We encountered an error saving %s.", self._cache_file.name, exc_info=e)
            return
        self._unsaved = 0

    def lookup(self, *, image: Path, image_hash: str) -> dict[str, Optional[BooruMatch]]:
        """Search each site we have a login for, or return the results remembered under `image_hash`.

        Parameters
        ----------
        image : :class:`Path`
            The image to search for.
        image_hash : :class:`str`
            The sha256 of `image`, which the results are remembered under.

        Returns
        -------
        :class:`dict[str, Optional[BooruMatch]]`
            The best match per site, or `None` for a site with no match.
            - A site whose search failed (a timeout or a server error) is left out, and searched again next time.

        """
        remembered: dict[str, Optional[dict[str, Any]]] = self._cache.get(image_hash, {})
        results: dict[str, Optional[BooruMatch]] = {}
        thumbnail: Optional[bytes] = None
        for site in self._logins:
            if site in remembered:
                entry: Optional[dict[str, Any]] = remembered[site]
                results[site] = BooruMatch.from_dict(entry) if entry is not None else None
                continue

            # We only build the thumbnail when a site still needs searching.
            if thumbnail is None:
                thumbnail = self._thumbnail(image=image)
                if thumbnail is None:
                    return results

            searched, match = self._search(site=site, thumbnail=thumbnail, name=image.name)
            if searched is False:
                continue
            results[site] = match
            remembered[site] = asdict(match) if match is not None else None

        if len(remembered) > 0:
            self._cache[image_hash] = remembered
            self._unsaved += 1
            # Save as we go, a Ctrl+C on a long `--booru-scan` should keep what we searched.
            if self._unsaved >= 25:
                self.save()
        return results

    def _thumbnail(self, *, image: Path) -> Optional[bytes]:
        try:
            with Image.open(image) as picture:
                picture.thumbnail(self.SEARCH_SIZE)
                buffer = io.BytesIO()
                picture.convert("RGB").save(buffer, format="JPEG", quality=90)
        except (OSError, UnidentifiedImageError) as e:
            self._logger.error("We failed to make a search copy of %s | Exception: %s", image.name, e)  # noqa: TRY400
            return None
        return buffer.getvalue()

    def _wait(self, *, site: str) -> None:
        # Keep `self._delay` seconds between two requests to the same site.
        wait: float = self._last_request.get(site, 0.0) + self._delay - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self._last_request[site] = time.monotonic()

    def _search(self, *, site: str, thumbnail: bytes, name: str) -> tuple[bool, Optional[BooruMatch]]:
        """Search `site` with IQDB for the picture in `thumbnail`.

        Returns
        -------
        :class:`tuple[bool, Optional[BooruMatch]]`
            If the search worked or not, and the best match scoring at least `min_score`.

        """
        url: str = self.SITES[site] + "/iqdb_queries.json"
        for attempt in range(1, 4):
            self._wait(site=site)
            try:
                response: requests.Response = self._session.post(
                    url,
                    files={"search[file]": (name, thumbnail, "image/jpeg")},
                    auth=self._logins[site],
                    timeout=90,
                )
            except requests.RequestException as e:
                self._logger.warning("We failed to reach %s (attempt %s of 3) | Exception: %s", site, attempt, e)
                time.sleep(10 * attempt)
                continue

            # 429 is the site's rate limit, a 5xx is the site having trouble. Each is worth another try later.
            if response.status_code == 429 or response.status_code >= 500:
                self._logger.warning("%s answered %s (attempt %s of 3).", site, response.status_code, attempt)
                time.sleep(30 * attempt)
                continue
            # Danbooru answers a new IQDB query with 201 Created.
            if response.status_code not in (200, 201):
                self._logger.error("%s refused the search with %s | %s", site, response.status_code, response.text[:200])
                return False, None
            return True, self._best_match(site=site, results=response.json())

        return False, None

    def _best_match(self, *, site: str, results: list[dict[str, Any]]) -> Optional[BooruMatch]:
        if len(results) == 0:
            return None
        best: dict[str, Any] = max(results, key=lambda result: result.get("score", 0))
        if best.get("score", 0) < self._min_score:
            return None
        post: dict[str, Any] = best.get("post") or {}
        return BooruMatch(
            site=site,
            post_id=best["post_id"],
            score=round(best["score"], 1),
            width=post.get("image_width") or 0,
            height=post.get("image_height") or 0,
            file_url=post.get("file_url"),
        )

    def download(self, *, match: BooruMatch, target: Path) -> Optional[Path]:
        """Download the original file of `match`'s post.

        Parameters
        ----------
        match : :class:`BooruMatch`
            The match whose original file we want.
        target : :class:`Path`
            The path to save the file to, without an extension. The file keeps the extension it has on the site.

        Returns
        -------
        :class:`Optional[Path]`
            The path of the downloaded file, or `None` if the download failed or the file is not a picture.
            - A file at that path from an earlier run is returned without downloading it again.

        """
        if match.file_url is None:
            return None

        path: Path = target.with_name(target.name + Path(urlparse(match.file_url).path).suffix)
        if path.exists():
            return path

        # Download to a `.part` file first. A failed download then never leaves a broken picture behind.
        partial: Path = path.with_name(path.name + ".part")
        self._wait(site=match.site)
        try:
            with self._session.get(match.file_url, stream=True, timeout=120) as response:
                response.raise_for_status()
                with partial.open("wb") as file:
                    for chunk in response.iter_content(chunk_size=1024 * 1024):
                        file.write(chunk)

            with Image.open(partial) as picture:
                picture.verify()
            partial.replace(path)

        except (requests.RequestException, OSError, UnidentifiedImageError) as e:
            self._logger.error("We failed to download %s post %s | Exception: %s", match.site, match.post_id, e)  # noqa: TRY400
            partial.unlink(missing_ok=True)
            return None
        return path

    @classmethod
    def same_picture(cls, *, original: Path, upgrade: Path) -> bool:
        """Check if `upgrade` is the same picture as `original`, only bigger.

        We shrink the two pictures to 128x128 greyscale and compare them pixel by pixel. A crop, an edit or a different colour
        version moves the pixels far more than resizing and JPEG compression do.

        Parameters
        ----------
        original : :class:`Path`
            The picture we have.
        upgrade : :class:`Path`
            The bigger copy we downloaded.

        Returns
        -------
        :class:`bool`
            If the two files are the same picture or not.

        """
        size: tuple[int, int] = (128, 128)
        try:
            with Image.open(original) as first, Image.open(upgrade) as second:
                # A crop changes the shape before it changes the pixels much, so check the aspect ratio first.
                if abs((first.width / first.height) / (second.width / second.height) - 1) > 0.01:
                    return False
                first_gray: Image.Image = first.convert("L").resize(size, Image.Resampling.LANCZOS)
                second_gray: Image.Image = second.convert("L").resize(size, Image.Resampling.LANCZOS)
        except (OSError, UnidentifiedImageError):
            return False
        difference: float = ImageStat.Stat(ImageChops.difference(first_gray, second_gray)).mean[0]
        return difference <= cls.SAME_PICTURE_DIFFERENCE
