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

import logging
import os
import warnings
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar, Optional

from PIL import Image, UnidentifiedImageError

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ("RealLifeCheck", "RealLifeScore")


@dataclass
class RealLifeScore:
    """How sure CLIP is that an image is a real-life photo."""

    real_life: float
    "The chance the image is a real-life photo, from 0 to 1. The `person` and `scenery` chances added together."
    person: float
    "The chance the image is a photo of a person, from 0 to 1."
    scenery: float
    "The chance the image is a photo of a building, a city or nature, from 0 to 1."
    label: str
    "The label CLIP picked, `anime`, `drawing`, `render`, `person` or `scenery`."

    @property
    def is_person(self) -> bool:
        """If the photo is more likely a person than scenery or not."""
        return self.person >= self.scenery


class RealLifeCheck:
    """Tell real-life photos apart from anime and art with CLIP, on the CPU.

    .. code-block:: python

        check = RealLifeCheck(threads=2, cache_dir=Path("models"))
        score = check.score(image=Path("picture.png"))
        if score is not None and score.real_life >= 0.9:
            ...

    - Loads PyTorch and the CLIP model on the first :meth:`score`, so a run with nothing to sort never loads them.
    - Downloads the model weights into `cache_dir` the first time, about 1.7 GB for ViT-L-14.

    .. note::
        PyTorch and open_clip are optional for ImageSorter. When either is missing :meth:`score` logs it once and
        returns `None`, and the images sort as usual.

    Parameters
    ----------
    model_name : :class:`str`, optional
        The open_clip model to use, by default "ViT-L-14".
        - The model needs `openai` weights, eg. "ViT-B-32" is smaller and faster but less sure on photo-like art.
    threads : :class:`int`, optional
        The CPU threads PyTorch may use, by default 2.
    cache_dir : :class:`Optional[Path]`, optional
        The folder the model weights download into, by default None (open_clip's own cache folder).

    """

    # label -> the prompts CLIP compares an image against. The prompts of a label are averaged into one.
    LABELS: ClassVar[dict[str, list[str]]] = {
        "anime": ["an anime illustration", "an anime wallpaper", "a manga drawing", "an anime girl illustration"],
        "drawing": ["a digital painting", "a drawing", "fan art", "a cartoon illustration", "concept art"],
        "render": ["a 3D render", "a video game screenshot", "a CGI character render"],
        "person": [
            "a photo of a woman",
            "a photo of a person",
            "a photo of a model",
            "a cosplay photo",
            "a selfie",
            "a photograph of a girl",
        ],
        "scenery": [
            "a photo of a building",
            "a photo of a city",
            "a landscape photograph",
            "a photo of nature",
            "a photo of a street",
            "a photo of the sky",
            "a photo of a car",
        ],
    }

    def __init__(self, *, model_name: str = "ViT-L-14", threads: int = 2, cache_dir: Optional[Path] = None) -> None:  # noqa: D107
        self._logger: logging.Logger = logging.getLogger()
        self._model_name: str = model_name
        self._threads: int = threads
        self._cache_dir: Optional[Path] = cache_dir
        # PyTorch and open_clip have no complete type hints, so these stay `Any`.
        self._torch: Any = None
        self._model: Any = None
        self._preprocess: Any = None
        self._text: Any = None
        self._failed: bool = False

    def _load(self) -> bool:
        if self._model is not None:
            return True
        if self._failed is True:
            return False

        # The Hugging Face download reports usage stats unless told not to.
        os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
        try:
            # Imported here and not at the top, so ImageSorter runs on a NAS without PyTorch when the check is off.
            import open_clip  # noqa: PLC0415  # pyright: ignore[reportMissingTypeStubs]
            import torch  # noqa: PLC0415
        except ImportError as e:
            self._logger.error("The real-life check needs torch and open_clip_torch installed, skipping it. | %s", e)  # noqa: TRY400
            self._failed = True
            return False

        self._logger.info("Loading the CLIP model %s for the real-life check...", self._model_name)
        # open_clip and the Hugging Face download log each step at INFO, which would fill the nightly log.
        root: logging.Logger = logging.getLogger()
        level: int = root.level
        root.setLevel(logging.WARNING)
        # huggingface_hub has a log handler of its own, and warns about a missing token that public models don't need.
        logging.getLogger("huggingface_hub").setLevel(logging.ERROR)
        try:
            with warnings.catch_warnings():
                # REAL_MIN and REVIEW_MIN were measured with the model as open_clip builds it here, QuickGELU warning
                # and all. Building it the other way changes every score.
                warnings.filterwarnings("ignore", message="QuickGELU mismatch")
                torch.set_num_threads(self._threads)
                created: Any = open_clip.create_model_and_transforms(  # pyright: ignore[reportUnknownMemberType]
                    self._model_name,
                    pretrained="openai",
                    cache_dir=str(self._cache_dir) if self._cache_dir is not None else None,
                )
            model: Any = created[0]
            preprocess: Any = created[2]
            tokenizer: Any = open_clip.get_tokenizer(self._model_name)  # pyright: ignore[reportUnknownMemberType]
            model.eval()
            with torch.no_grad():
                labels: list[Any] = []
                for prompts in self.LABELS.values():
                    encoded: Any = model.encode_text(tokenizer(prompts))
                    encoded /= encoded.norm(dim=-1, keepdim=True)
                    mean: Any = encoded.mean(0)
                    labels.append(mean / mean.norm())
                self._text = torch.stack(labels)

        except (OSError, RuntimeError, ValueError) as e:
            root.setLevel(level)
            self._logger.exception("We failed to load the CLIP model %s, skipping the real-life check.", self._model_name, exc_info=e)
            self._failed = True
            return False

        finally:
            root.setLevel(level)

        self._torch = torch
        self._model = model
        self._preprocess = preprocess
        return True

    def score(self, *, image: Path) -> Optional[RealLifeScore]:
        """Score how likely `image` is a real-life photo.

        Parameters
        ----------
        image : :class:`Path`
            The image to score.

        Returns
        -------
        :class:`Optional[RealLifeScore]`
            The scores for `image`, or `None` if the image or the model failed to load.

        """
        if self._load() is False:
            return None

        try:
            with Image.open(image) as picture:
                # JPEGs decode at a fraction of their size when we only need 224px, which saves most of the load time.
                picture.draft("RGB", (448, 448))
                pixels: Any = self._preprocess(picture.convert("RGB"))
        except (OSError, UnidentifiedImageError) as e:
            self._logger.error("We failed to open %s for the real-life check | Exception: %s", image.name, e)  # noqa: TRY400
            return None

        with self._torch.no_grad():
            encoded: Any = self._model.encode_image(pixels.unsqueeze(0))
            encoded /= encoded.norm(dim=-1, keepdim=True)
            chances: list[float] = (100 * encoded @ self._text.T).softmax(-1)[0].tolist()

        by_label: dict[str, float] = dict(zip(self.LABELS, chances, strict=True))
        return RealLifeScore(
            real_life=by_label["person"] + by_label["scenery"],
            person=by_label["person"],
            scenery=by_label["scenery"],
            label=max(by_label, key=lambda label: by_label[label]),
        )
