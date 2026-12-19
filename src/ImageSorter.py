# Image Sorter
# By k8thekat - 4/10/2021

import hashlib
import json
import logging
import shutil
import sys
from argparse import ArgumentParser, Namespace
from configparser import ConfigParser
from pathlib import Path
from typing import TYPE_CHECKING, Optional, TypedDict, Union

from PIL import Image, UnidentifiedImageError

from booru import BooruMatch, BooruSearch
from real_life import RealLifeCheck, RealLifeScore

if TYPE_CHECKING:
    from collections.abc import Generator
    from io import TextIOWrapper

__version__ = "1.0.0"


class ImageRes(TypedDict):
    """Image Resolution data structure.

    name: `str` \n
    dimensions: `tuple[int, int]`
    """  # noqa: D301

    name: str
    dimensions: tuple[int, int]


class ImageArgs(Namespace):
    """Generic namespace for :class:`ArgumentParser`."""

    f: Path
    b: bool
    booru_scan: Optional[Path]


class ImageSorter:  # noqa: D101
    def __init__(self) -> None:  # noqa: D107
        parser = ArgumentParser(description="Python Image Sorter")
        parser.add_argument("-f", help="The path to your settings.ini file", required=False, type=Path, default=Path(__file__).parent)
        parser.add_argument("-b", help="Auto confirm prompts (duplicates are deleted)", action="store_true")
        parser.add_argument(
            "--booru-scan",
            help="Search Danbooru and AIBooru for each image in this folder instead of sorting. Needs [BOORU] in settings.ini.",
            type=Path,
            default=None,
        )
        self._args: ImageArgs = parser.parse_args(namespace=ImageArgs())

        logging.basicConfig(
            format="%(asctime)s [%(levelname)s]  %(message)s",
            level=logging.INFO,
            datefmt="%m/%d/%Y %I:%M:%S %p",
            handlers=[logging.StreamHandler(sys.stdout)],
        )
        self._logger = logging.getLogger()

        self._ImageResolutions: list[ImageRes] = [
            {"name": "Low Res", "dimensions": (1440, 900)},
            {"name": "Mid Res", "dimensions": (1920, 1440)},
            {"name": "High Res", "dimensions": (2560, 1600)},
            {"name": "UHD Res", "dimensions": (3840, 2160)},
            {"name": "UHDP Res", "dimensions": (9000, 9000)},
            {"name": "Phone Res", "dimensions": (1080, 2400)},
        ]

        # default directories
        self._source_dir: Path
        self._destination_dir: Path
        self._directories: dict[str, str] = {
            "_source_dir": "Source directory:",
            "_destination_dir": "Destination directory:",
        }

        # util
        # if self._args.f != Path(__file__).parent:
        # Clearly we passed in a custom path, place the db right next to the settings file.
        self._hash_file: Path = (
            self._args.f.parent.joinpath("hashdatabase.json") if self._args.f != Path(__file__).parent else Path(__file__).parent
        )
        # {"b7abe0e999528837a9588bdf82f37183262b9f0775772491468a78107c285d96": "h:\\picture\\anime\\037533e1272fd9f6fd860abac4c5f1c3.png"}
        self._temp_hash_list: dict[str, str] = {}
        self._duplicate_images: list[Path] = []

        # sort settings
        self._sort_wallpapers: bool = False
        self._sort_recursive: bool = False
        self._hash_pictures: bool = False
        self._settings: dict[str, str] = {
            "_sort_wallpapers": "Would you like to separate Wallpaper sized pictures into their own folder? 'y/N' (default: N): ",
            "_sort_recursive": "Would you like the search to recursive? 'y/N' (default: N): ",
            "_hash_pictures": "Would you like to check for duplicate images? 'y/N' (default: N): ",
        }

        # these settings can be changed via `settings.ini`
        self._file_types: tuple[str, ...] = (".png", ".jpg", ".webp", ".jpeg")
        self._ignore_directories: list[str] = [
            "low res",
            "mid res",
            "high res",
            "uhd res",
            "phone res",
            "uhdp res",
            "wallpapers",
        ]
        self._scale_factor: float = 1.3
        # height divided by width. An image at least this tall for its width goes to Phone Res, a 9:16 phone screen is 1.78.
        self._phone_scale_factor: float = 1.7
        self._phone_dir_name: str = "Phone Res"

        # What to do with duplicate images found while sorting.
        # prompt: ask y/N per image (falls back to `review` when nobody can answer, eg cron)
        # review: move them into `self._duplicates_dir` to look over later
        # delete: delete them without asking
        # keep: leave them in the source directory
        self._duplicate_modes: tuple[str, ...] = ("prompt", "review", "delete", "keep")
        self._duplicate_mode: str = "prompt"
        self._duplicates_dir_name: str = "Duplicates"

        # Danbooru and AIBooru reverse search, opt-in with `[BOORU] ENABLED = true` in settings.ini.
        # AIBooru matches move to `self._ai_dir`, bigger copies download into `<DESTINATION>/Upgrades`.
        self._booru: Optional[BooruSearch] = None
        self._ai_dir: Optional[Path] = None
        self._upgrades_dir_name: str = "Upgrades"

        # Real-life photo check with CLIP, opt-in with `[REAL_LIFE] ENABLED = true` in settings.ini.
        # A sure photo moves to `self._person_dir` or `self._scenery_dir`, an unsure one to `self._review_dir`.
        self._real_life: Optional[RealLifeCheck] = None
        self._person_dir: Optional[Path] = None
        self._scenery_dir: Optional[Path] = None
        self._review_dir: Optional[Path] = None
        self._real_life_min: float = 0.9
        self._review_min: float = 0.3

        self._use_default: bool = True  # default to prompts always..

    def start(self) -> None:
        """Call to loading settings and start sorting."""
        if self._args.f:
            self._load_settings()

        if self._args.booru_scan is not None:
            self._booru_scan_start(folder=self._args.booru_scan)
            return

        # prompt setting change (if no file)
        if self._use_default:
            self._user_settings_prompts()
            self._user_directory_prompts()

        self._image_dir_creation()
        if self._hash_pictures:
            self._hash_database_load()

        try:
            self._image_sort(self._image_list_generator())
            # done sorting; so lets handle our duplicates.
            self._handle_duplicates()
        finally:
            # Always save, a crash or Ctrl+C should not throw away the hashes of images we already moved.
            if self._hash_pictures:
                self._hash_database_save()
            if self._booru is not None:
                self._booru.save()
        self._logger.info("Finished sorting...")

    def _handle_duplicates(self) -> None:
        """Deal with `self._duplicate_images` according to `self._duplicate_mode`."""
        if len(self._duplicate_images) == 0:
            return

        mode: str = "delete" if self._args.b else self._duplicate_mode
        # Under cron stdin is not a terminal, so `input()` raises EOFError. That stopped every nightly run from 11/3/2026 on.
        if mode == "prompt" and not sys.stdin.isatty():
            self._logger.warning("Nobody can answer the duplicate prompt (no terminal), so we move them to review instead.")
            mode = "review"

        if mode == "prompt":
            self._delete(bulk=len(self._duplicate_images) > 5)
        elif mode == "review":
            self._move_duplicates()
        elif mode == "delete":
            self._logger.info("Deleting %s duplicate images...", len(self._duplicate_images))
            self.byass_duplicate_delete()
        else:
            self._logger.info("Found %s duplicate images. We left them in place.", len(self._duplicate_images))

    def _move_duplicates(self) -> None:
        """Move duplicate images into `<SOURCE>/Duplicates` so they can be looked over later."""
        review_dir: Path = self._source_dir.joinpath(self._duplicates_dir_name)
        review_dir.mkdir(exist_ok=True)
        self._logger.info("Moving %s duplicate images to %s", len(self._duplicate_images), review_dir.as_posix())
        for image in self._duplicate_images:
            try:
                shutil.move(image.as_posix(), self._free_path(review_dir, image).as_posix())
            except OSError as e:
                self._logger.exception("We encountered an error moving duplicate %s.", image.name, exc_info=e)

    @staticmethod
    def _free_path(directory: Path, image: Path) -> Path:
        """Return `directory/image.name`, or `directory/<stem>_<n><suffix>` with the first `n` that is not taken."""
        target: Path = directory.joinpath(image.name)
        count: int = 1
        while target.exists():
            target = directory.joinpath(f"{image.stem}_{count}{image.suffix}")
            count += 1
        return target

    @staticmethod
    def _get_list(data: list[str]) -> list[str]:
        """Stripping whitespace and quotes while lowercasing all the values."""
        return [value.strip().strip('"').lower() for value in data]

    def _load_settings(self) -> None:
        """If the user passed in a `settings.ini` to the `-f` arg; this will load the settings.

        If successful; sets `self._use_default = False`
        """
        # self._setting_file: Path = Path(self._args.f).joinpath("settings.ini")
        self._setting_file: Path = Path(self._args.f)

        # this check does two things; verify the path exists and the file exists.
        if self._setting_file.is_file():
            # open config file
            settings = ConfigParser(inline_comment_prefixes="#")
            # read config file
            settings.read(self._setting_file.as_posix())
            # directories
            self._source_dir = Path(settings.get("DIRECTORIES", "SOURCE"))
            self._destination_dir = Path(settings.get("DIRECTORIES", "DESTINATION"))
            # need to validate SOURCE and DESTINATION
            if not self._source_dir.exists():
                self._logger.error("The SOURCE path you provided is not valid. -> %s", self._source_dir)
                sys.exit(1)
            if not self._destination_dir.exists():
                self._logger.error("The DESTINATION path you provided is not valid. -> %s", self._destination_dir)
                sys.exit(1)

            # wallpapers
            self._sort_wallpapers = settings.getboolean("WALLPAPERS", "SORT")
            self._scale_factor = settings.getfloat("WALLPAPERS", "SCALE_FACTOR")
            # optional, older settings.ini files don't have it.
            self._phone_scale_factor = settings.getfloat("WALLPAPERS", "PHONE_SCALE_FACTOR", fallback=self._phone_scale_factor)

            # settings
            self._sort_recursive = settings.getboolean("SETTINGS", "RECURSIVE")
            self._hash_pictures = settings.getboolean("SETTINGS", "HASH")
            self._file_types = tuple(self._get_list(settings.get("SETTINGS", "FILE_TYPES").split(",")))
            self._ignore_directories = self._get_list(settings.get("SETTINGS", "IGNORE_DIR").split(","))
            # optional, older settings.ini files don't have it.
            mode: str = settings.get("SETTINGS", "DUPLICATES", fallback="prompt").strip().strip('"').lower()
            if mode not in self._duplicate_modes:
                self._logger.error("DUPLICATES must be one of %s, got %r. Using prompt.", ", ".join(self._duplicate_modes), mode)
                mode = "prompt"
            self._duplicate_mode = mode
            # never sort our own review folder back out of the source directory.
            self._ignore_directories.append(self._duplicates_dir_name.lower())
            # optional, booru search is opt-in and older settings.ini files don't have it.
            if settings.getboolean("BOORU", "ENABLED", fallback=False) is True:
                self._booru_setup(settings=settings)
            # optional, the real-life check is opt-in and older settings.ini files don't have it.
            if settings.getboolean("REAL_LIFE", "ENABLED", fallback=False) is True:
                self._real_life_setup(settings=settings)

            self._use_default = False
            self._logger.info("Finished loading settings.ini")

        else:  # If the file doesn't exist or is improper; use default settings.
            self._logger.error("Failed to load Settings; reverting to default Settings.")

    def _user_directory_prompts(self) -> None:
        """Prompt for user input of Source/Destination directories."""
        for key, value in self._directories.items():
            while 1:
                user_choice: str = input(value)
                # if no entry; exit..
                if len(user_choice) == 0:
                    self._logger.critical("Exiting...")
                    sys.exit(1)

                # validate the path
                if Path(user_choice.strip()).exists():
                    self.__setattr__(key, Path(user_choice.strip()))
                    break
                self._logger.error("Directory does not exist; please re-enter.")

    def _user_settings_prompts(self) -> None:
        """Prompts configuration choices to determine how to sort.

        `self._sort_wallpapers: bool = False`
        `self._sort_recursive: bool = False`
        `self._hash_pictures: bool = False`
        """
        for key, value in self._settings.items():
            while 1:
                user_choice: str = input(value)
                # if no entry; use default and break to next entry.
                if len(user_choice) == 0:
                    break

                if user_choice.lower() == "y":
                    self.__setattr__(key, True)
                    break

                # if the results DON'T match y or n; prompt again.
                if user_choice.lower() != "n":
                    self._logger.error("Your entry was invalid; please select between (y/N)")

    def _image_dir_creation(self) -> None:
        """Creates Directories based upon `self._ImageResolutions` "name" field."""
        for entry in self._ImageResolutions:
            cur_path: Path = self._destination_dir.joinpath(entry["name"])
            if not cur_path.exists():
                cur_path.mkdir()
                self._logger.info("%s folder created!", entry["name"])

        if self._sort_wallpapers:
            cur_path: Path = self._destination_dir.joinpath("Wallpapers")
            if not cur_path.exists():
                cur_path.mkdir()
                self._logger.info("Wallpapers folder created!")

    def _image_list_generator(self) -> list[Path]:
        """Creates a list of Path objects of all images that match `self._file_types`.

        IF `self._sort_recursive == True` it will also `glob` all matching `file_types` of sub directories.
        """
        _image_list: list[Path] = []
        for file in self._source_dir.iterdir():
            if file.is_file() and file.name.lower().endswith(self._file_types):
                _image_list.append(file)

            if file.is_dir():
                # Ignore our self._destination_path if it is in the same directory as self._source_path.
                if file.absolute() == self._destination_dir.absolute() or file.name.lower() in self._ignore_directories:
                    # self._logger.warn(f"Found an unwanted directory {file.name}; skipping~")
                    continue

                if self._sort_recursive:
                    for suffix in self._file_types:
                        file_list: Generator[Path, None, None] = file.glob(("*" + suffix))
                        _image_list.extend(list(file_list))
                        # for sub_file in file_list:

        return _image_list

    def _sort_dir(self, *, width: int, height: int) -> Path:
        """Pick where an image of `width` by `height` sorts into: `Wallpapers` or a resolution folder.

        - A wide image goes to `Wallpapers`, when `[WALLPAPERS] SORT` is on.
        - A tall image goes to `Phone Res`, by its shape like `Wallpapers`.
        - Any other image goes to the smallest resolution folder it fits inside.
          - Its long side is compared to the folder's width and its short side to the folder's height.

        Parameters
        ----------
        width : :class:`int`
            The width of the image.
        height : :class:`int`
            The height of the image.

        Returns
        -------
        :class:`Path`
            The folder under `self._destination_dir` the image belongs in.

        """
        # image sorting of wallpapers
        if self._sort_wallpapers and (width / height) > self._scale_factor:
            return self._destination_dir.joinpath("Wallpapers")

        # The old check took the last folder where either side fit, which put every image in Phone Res or UHDP Res.
        # _output_dir: Path = self._destination_dir
        # # image sorting via dictionary dimensions comparison" > = GREATER THAN | < = LESS THAN "
        # # imageres is the dictionary with all dimensions
        # # range function starts at X value and ends at Y-1 (range(X,Y-1)) count = interation value
        # # value 1, value 2 = IMGRES[int][dictionary key]
        # # if value 1 >= cur_image.width(opened image) and value 2 >= cur_image.height(opened image)
        # for move in range(len(self._ImageResolutions)):
        #     imagewidth, imageheight = self._ImageResolutions[move]["dimensions"]
        #     if not (imagewidth >= width) and not (imageheight >= height):
        #         continue
        #     else:
        #         _output_dir = self._destination_dir.joinpath(self._ImageResolutions[move]["name"])
        # return _output_dir

        # tall images sort by their shape, the same way wide ones go to Wallpapers.
        if (height / width) >= self._phone_scale_factor:
            return self._destination_dir.joinpath(self._phone_dir_name)

        # A portrait is measured like its landscape twin, so a 1200x1800 and a 1800x1200 land in the same folder.
        long_side: int = max(width, height)
        short_side: int = min(width, height)
        sizes: list[ImageRes] = [entry for entry in self._ImageResolutions if entry["name"] != self._phone_dir_name]
        for entry in sizes:
            max_width, max_height = entry["dimensions"]
            if long_side <= max_width and short_side <= max_height:
                return self._destination_dir.joinpath(entry["name"])

        # Bigger than our largest folder, it goes in the largest one.
        return self._destination_dir.joinpath(sizes[-1]["name"])

    def _image_sort(self, image_list: list[Path]) -> None:  # noqa: C901
        """Sorts images into their respective resolution boundaries specified by `self._ImageResolutions` or into a `Wallpaper` folder if enabled."""
        cur_image: Union[Image.Image, None] = None
        self._logger.info("Found %s images to sort...", len(image_list))
        for image in image_list:
            _output_dir: Path = self._destination_dir
            try:
                with image.open("rb") as fp:
                    cur_image_hash: str = hashlib.sha256(fp.read()).hexdigest()
                # cur_image_hash: str = hashlib.sha256(open(image.as_posix(), "rb").read()).hexdigest()
                cur_image = Image.open(image)

            except UnidentifiedImageError as e:
                self._logger.warning("We failed to identifiy the image. %s | Exception %s", image.name, e)
                continue

            except Exception as e:  # noqa: BLE001
                self._logger.error("We encountered an error opening %s | Exception: %s", image.name, e)  # noqa: TRY400
                continue

            # Close the image so we dont get a file access error.
            cur_image.close()
            _output_dir = self._sort_dir(width=cur_image.width, height=cur_image.height)

            if self._hash_pictures:
                if cur_image_hash not in self._temp_hash_list:
                    self._temp_hash_list[cur_image_hash] = _output_dir.joinpath(image.name).as_posix()
                else:
                    if self._validate_file_hash(image, cur_image_hash, _output_dir.joinpath(image.name)):
                        continue

            if self._booru is not None:
                booru_dir: Optional[Path] = self._booru_check(
                    image=image,
                    image_hash=cur_image_hash,
                    output_dir=_output_dir,
                    size=cur_image.size,
                )
                # a bigger copy of the same picture took this image's place, nothing is left to move.
                if booru_dir is None:
                    continue
                if booru_dir != _output_dir and self._hash_pictures:
                    self._temp_hash_list[cur_image_hash] = booru_dir.joinpath(image.name).as_posix()
                _output_dir = booru_dir

            # A booru match is art, so only images no booru has get the real-life check.
            if self._real_life is not None and (self._booru is None or self._booru.has_match(image_hash=cur_image_hash) is False):
                real_life_dir: Path = self._real_life_check(image=image, output_dir=_output_dir)
                if real_life_dir != _output_dir and self._hash_pictures:
                    self._temp_hash_list[cur_image_hash] = real_life_dir.joinpath(image.name).as_posix()
                _output_dir = real_life_dir

            # Move our image to the destination path we set.
            try:
                shutil.move(image.as_posix(), _output_dir)
                self._logger.info("Moved %s | %s >> %s", image.name, self._source_dir.as_posix(), _output_dir.as_posix())

            except shutil.Error as e:
                # we only care about duplicate file/path issues.
                self._logger.debug("Duplicate File Error. | %s", (isinstance(e.args[0], str) and e.args[0].startswith("Destination path")))
                if isinstance(e.args[0], str) and e.args[0].startswith("Destination path"):
                    # This typically triggers if the image failed the _validate_file_hash.
                    if image in self._duplicate_images:
                        continue

                    # Try to move picture A into dir; dir has pic A already (so we will call it pic B). We compare the has of pic A to pic B.
                    # if the has of pic A and pic B match; we should skip moving pic A entirely.
                    # _image_output: str = _output_dir.joinpath(image.name).as_posix()
                    _image_output: Path = _output_dir.joinpath(image.name)
                    # file hash comparison => open(file), "rb" = read binary , read file and digest = hash results
                    file2hash: str = hashlib.sha256(_image_output.open("rb").read()).hexdigest()
                    # file2hash: str = hashlib.sha256(open(_image_output, "rb").read()).hexdigest()
                    self._logger.debug("Hash comparison. | %s ", cur_image_hash == file2hash)
                    if cur_image_hash == file2hash:
                        self._duplicate_images.append(image)
                        continue

                    else:  # noqa: RET507
                        # Different image, same name: move it in as `<stem>_<n><suffix>` with the first free `n`.
                        _file_output: Path = self._free_path(_output_dir, image)
                        try:
                            shutil.move(image.as_posix(), _file_output.as_posix())
                            self._logger.warning(
                                "Duplicate file name found at %s --> Renamed file to %s",
                                _image_output.as_posix(),
                                _file_output.name,
                            )
                            if self._hash_pictures:
                                self._temp_hash_list[cur_image_hash] = _file_output.as_posix()
                        except OSError as e:
                            self._logger.exception("We encountered an error renaming %s.", image.name, exc_info=e)
                else:
                    self._logger.exception("We encountered an error moving %s.", image.name, exc_info=e)

            except PermissionError as e:
                self._logger.exception("We encountered a Permissions Error when moving %s.", image.name, exc_info=e)

            except OSError as e:
                self._logger.exception("We encountered an error moving %s.", image.name, exc_info=e)
                continue

    def _hash_database_load(self) -> None:
        """Loads our `hashdatabase.json` if it exists; otherwise creates the file in the current working directory."""
        temp_file: TextIOWrapper
        if self._hash_file.exists():
            with self._hash_file.open() as temp_file:
                # temp_file = open(self._hash_file)

                try:
                    self._temp_hash_list = json.load(temp_file)
                except json.decoder.JSONDecodeError as e:
                    self._logger.exception("We encountered a Decode Error when loading hashdatabase.json.", exc_info=e)
                    temp_file.close()
                    return

                temp_file.close()
                self._logger.info("loaded hashdatabase.json")

        else:
            self._hash_file.open("x").close()
            # temp_file = open(self._hash_file, "x")
            # temp_file.close()
            self._logger.warning("Unable to find hashdatabase.json, creating the database.")

    def _hash_database_save(self) -> None:
        """Hash List Save."""
        # temp_file: TextIOWrapper = open(self._hash_file, "w")  # w = overwrite
        # saves my hash list to a new file with each entry spaced out by a new line.
        with self._hash_file.open("w") as temp_file:
            try:
                json.dump(self._temp_hash_list, temp_file, indent="\n")
            except Exception as e:
                self._logger.exception("We encountered an Error when saving our hashdatabase.json.", exc_info=e)
                # temp_file.close()
                return
            self._logger.info("Saved hashdatabase.json")
            # temp_file.close()
            return

    def _delete(self, bulk: bool = False) -> None:
        """Prompts users with a choice to delete images from `self._duplicate_images`."""
        _confirm: str = "n"
        _exit: bool = False
        _count: int = len(self._duplicate_images)
        self._logger.info("Found %sduplicate images...", _count)

        for image in self._duplicate_images:
            reply: str = "Delete duplicate file? " + self._source_dir.joinpath(image.name).as_posix() + "(y/N)? :"
            if _confirm == "y":
                image.unlink()
                # os.remove(image.as_posix())
                continue

            if _exit:
                break

            while 1:
                if bulk:
                    reply = f"Delete all {(_count)} duplicate images (y/N)? :"

                confirm: str = input(reply).lower()
                if len(confirm) == 0 or confirm == "n":
                    if bulk:
                        _exit = True
                    break

                if confirm == "y":
                    if bulk:
                        _confirm = "y"
                    image.unlink()
                    # os.remove(image.as_posix())
                    break

                if confirm != "n":
                    self._logger.error("Your entry was invalid; please select between 'y/N'")
                    continue

    def byass_duplicate_delete(self) -> None:
        for image in self._duplicate_images:
            image.unlink()
        return

    def _validate_file_hash(self, image_dir: Path, image_hash: str, image_output_path: Path) -> bool | None:
        """Compares the hash of the current image against the hash of the image in the DB.

        If the current image hash exists in the DB.
           We use the existing hash and open the file path it specifies.

           `IF the file path NO LONGER exists` we update the DB with the current image's output directory and hash then continue.

           `ELSE` We then re-hash the file path from the DB against the current image hash;

        `IF they MATCH` we add the current image as a duplicate image and prompt deletion later.

        `IF they DO NOT` match we update the file path with the current image's output directory (if it changes) and continue.

        `IF` by any chance the hash of the existing file path already exists;
        we continue the above process of the existing image against the DB's existing image path.. etc etc..
        """
        # need to compare the new image and the old image hashs
        # need to update the hash list if they no longer match.
        # using the "hash" that already exists as a key to get a Path(str)
        _existing_file: Path = Path(self._temp_hash_list[image_hash])

        # if the hash path is invalid; update the hash and the path entry.
        if not _existing_file.exists():
            self._temp_hash_list[image_hash] = image_output_path.as_posix()
            return False

        # the file path exists; compare the old image to the new one.
        else:  # noqa: RET505
            # _temp_hash: str = hashlib.sha256(open(_existing_file.as_posix(), "rb").read()).hexdigest()
            _temp_hash: str = hashlib.sha256(_existing_file.open("rb").read()).hexdigest()
            if _temp_hash == image_hash:
                self._duplicate_images.append(image_dir)
                return True

            if _temp_hash not in self._temp_hash_list:
                # first we update our DB with the new hash and get its path using the old hash.
                # then we update the old hash with a new path.
                self._temp_hash_list[_temp_hash] = _existing_file.as_posix()
                self._temp_hash_list[image_hash] = image_output_path.as_posix()

            else:
                # if the new hash is "somehow" in the DB already; perform a validation.
                self._validate_file_hash(_existing_file, _temp_hash, image_output_path)
        return None

    def _booru_setup(self, *, settings: ConfigParser) -> None:
        """Turn on the Danbooru and AIBooru search from the `[BOORU]`, `[DANBOORU]` and `[AIBOORU]` sections of settings.ini.

        Parameters
        ----------
        settings : :class:`ConfigParser`
            The loaded settings.ini.

        """
        logins: dict[str, tuple[str, str]] = {}
        for site in BooruSearch.SITES:
            username: str = settings.get(site.upper(), "USERNAME", fallback="").strip().strip('"')
            api_key: str = settings.get(site.upper(), "API_KEY", fallback="").strip().strip('"')
            if len(username) > 0 and len(api_key) > 0:
                logins[site] = (username, api_key)

        if len(logins) == 0:
            self._logger.error("BOORU is enabled, but settings.ini has no [DANBOORU] or [AIBOORU] login. Skipping the booru search.")
            return

        ai_dir: str = settings.get("BOORU", "AI_DIR", fallback="").strip().strip('"')
        if len(ai_dir) > 0:
            if Path(ai_dir).exists():
                self._ai_dir = Path(ai_dir)
            else:
                self._logger.error("The AI_DIR path you provided is not valid, AI images will sort as usual. -> %s", ai_dir)

        self._booru = BooruSearch(
            logins=logins,
            cache_file=self._setting_file.with_name("boorudatabase.json"),
            min_score=settings.getfloat("BOORU", "MIN_SCORE", fallback=85.0),
            delay=settings.getfloat("BOORU", "DELAY", fallback=2.0),
        )
        # never sort our own upgrades folder back out of the source directory.
        self._ignore_directories.append(self._upgrades_dir_name.lower())
        self._logger.info("Booru search is on for %s", ", ".join(logins))

    def _real_life_setup(self, *, settings: ConfigParser) -> None:
        """Turn on the real-life photo check from the `[REAL_LIFE]` section of settings.ini.

        Parameters
        ----------
        settings : :class:`ConfigParser`
            The loaded settings.ini.

        """
        person_dir: str = settings.get("REAL_LIFE", "PERSON_DIR", fallback="").strip().strip('"')
        if len(person_dir) == 0 or Path(person_dir).exists() is False:
            self._logger.error("The REAL_LIFE PERSON_DIR path you provided is not valid, skipping the real-life check. -> %s", person_dir)
            return
        # optional, an empty SCENERY_DIR uses PERSON_DIR.
        scenery_dir: str = settings.get("REAL_LIFE", "SCENERY_DIR", fallback="").strip().strip('"') or person_dir
        if Path(scenery_dir).exists() is False:
            self._logger.error("The REAL_LIFE SCENERY_DIR path you provided is not valid, skipping the real-life check. -> %s", scenery_dir)
            return
        review_dir: str = settings.get("REAL_LIFE", "REVIEW_DIR", fallback="").strip().strip('"')

        self._person_dir = Path(person_dir)
        self._scenery_dir = Path(scenery_dir)
        self._review_dir = Path(review_dir) if len(review_dir) > 0 else self._destination_dir.joinpath("Real Life Review")
        self._real_life_min = settings.getfloat("REAL_LIFE", "REAL_MIN", fallback=self._real_life_min)
        self._review_min = settings.getfloat("REAL_LIFE", "REVIEW_MIN", fallback=self._review_min)
        self._real_life = RealLifeCheck(
            model_name=settings.get("REAL_LIFE", "MODEL", fallback="ViT-L-14").strip().strip('"'),
            threads=settings.getint("REAL_LIFE", "THREADS", fallback=2),
            # The model weights download next to settings.ini, where DSM's own clean-ups don't reach.
            cache_dir=self._setting_file.parent.joinpath("models"),
        )
        # never sort our own review folder back out of the source directory.
        self._ignore_directories.append(self._review_dir.name.lower())
        self._logger.info("The real-life check is on, sure photos go to %s", self._person_dir.as_posix())

    def _real_life_check(self, *, image: Path, output_dir: Path) -> Path:
        """Score `image` with CLIP, then pick the folder it moves to.

        - At `self._real_life_min` or higher, a photo of a person moves to `self._person_dir` and other photos to
          `self._scenery_dir`.
        - From `self._review_min` up to `self._real_life_min` the image moves to `self._review_dir` to be looked over.

        Parameters
        ----------
        image : :class:`Path`
            The image to check.
        output_dir : :class:`Path`
            The folder `image` moves to when it is not a real-life photo.

        Returns
        -------
        :class:`Path`
            The folder `image` should move to.

        """
        if self._real_life is None or self._person_dir is None or self._scenery_dir is None or self._review_dir is None:
            return output_dir

        score: Optional[RealLifeScore] = self._real_life.score(image=image)
        if score is None:
            return output_dir

        if score.real_life >= self._real_life_min:
            folder: Path = self._person_dir if score.is_person is True else self._scenery_dir
            self._logger.info("Found a real-life photo %s (%s, score %.2f).", image.name, score.label, score.real_life)
            return folder

        if score.real_life >= self._review_min:
            self._review_dir.mkdir(exist_ok=True)
            self._logger.info("%s may be a real-life photo (score %.2f), moving it to review.", image.name, score.real_life)
            return self._review_dir
        return output_dir

    def _booru_check(self, *, image: Path, image_hash: str, output_dir: Path, size: tuple[int, int]) -> Optional[Path]:
        """Search Danbooru and AIBooru for `image`, then pick the folder it moves to.

        - An AIBooru match moves into `self._ai_dir`, when Danbooru has no match.
        - A bigger copy on Danbooru downloads into `<DESTINATION>/Upgrades`, and takes the image's place when it is the
          same picture.

        Parameters
        ----------
        image : :class:`Path`
            The image to search for.
        image_hash : :class:`str`
            The sha256 of `image`.
        output_dir : :class:`Path`
            The folder `image` moves to without the booru search.
        size : :class:`tuple[int, int]`
            The width and height of `image`.

        Returns
        -------
        :class:`Optional[Path]`
            The folder `image` should move to, or `None` when a bigger copy took its place.
            - With `None`, `image` sits in `<DESTINATION>/Upgrades/Replaced`.

        """
        if self._booru is None:
            return output_dir

        matches: dict[str, Optional[BooruMatch]] = self._booru.lookup(image=image, image_hash=image_hash)
        # Danbooru bans AI art. An AIBooru match only counts when Danbooru found nothing or we have no Danbooru login.
        # A Danbooru search that failed this run leaves "danbooru" out of `matches`, and the image sorts as usual.
        danbooru_clear: bool = ("danbooru" in matches and matches["danbooru"] is None) or "danbooru" not in self._booru.sites
        if matches.get("aibooru") is not None and danbooru_clear is True:
            # We don't keep AI art, so it never gets a bigger copy. It waits in `self._ai_dir` to be cleared out.
            self._logger.info("Found %s on AIBooru.", image.name)
            return self._ai_dir if self._ai_dir is not None else output_dir

        # AIBooru only hosts AI art, so a bigger copy only comes from Danbooru.
        match: Optional[BooruMatch] = matches.get("danbooru")
        if match is None or match.file_url is None or match.pixels <= size[0] * size[1]:
            return output_dir

        if self._booru_upgrade(image=image, image_hash=image_hash, match=match) is True:
            return None
        return output_dir

    def _booru_upgrade(self, *, image: Path, image_hash: str, match: BooruMatch) -> bool:
        """Download the bigger copy of `image` from `match`, and let it take the image's place when it is the same picture.

        Parameters
        ----------
        image : :class:`Path`
            The image we have.
        image_hash : :class:`str`
            The sha256 of `image`.
        match : :class:`BooruMatch`
            The Danbooru post with the bigger copy.

        Returns
        -------
        :class:`bool`
            If the bigger copy took the image's place or not.
            - A bigger copy that is a different picture (a crop, an edit) stays in `<DESTINATION>/Upgrades` for review.

        """
        if self._booru is None:
            return False

        upgrades_dir: Path = self._destination_dir.joinpath(self._upgrades_dir_name)
        upgrades_dir.mkdir(exist_ok=True)
        upgrade: Optional[Path] = self._booru.download(
            match=match,
            target=upgrades_dir.joinpath(f"{image.stem}_{match.site}_{match.post_id}"),
        )
        if upgrade is None:
            return False

        if BooruSearch.same_picture(original=image, upgrade=upgrade) is False:
            self._logger.info(
                "Found a bigger copy of %s on %s (%sx%s) that may be edited, saved to %s for review.",
                image.name,
                match.site,
                match.width,
                match.height,
                upgrade.as_posix(),
            )
            return False

        with Image.open(upgrade) as picture:
            new_dir: Path = self._sort_dir(width=picture.width, height=picture.height)
        new_dir.mkdir(parents=True, exist_ok=True)
        replaced_dir: Path = upgrades_dir.joinpath("Replaced")
        replaced_dir.mkdir(exist_ok=True)

        # The bigger copy keeps our file name, with the extension it has on the site.
        target: Path = self._free_path(new_dir, Path(image.stem + upgrade.suffix))
        replaced: Path = self._free_path(replaced_dir, image)
        try:
            shutil.move(upgrade.as_posix(), target.as_posix())
            shutil.move(image.as_posix(), replaced.as_posix())
        except OSError as e:
            self._logger.exception("We encountered an error replacing %s with its bigger copy.", image.name, exc_info=e)
            return False

        self._logger.info(
            "Replaced %s with a %sx%s copy from %s >> %s",
            image.name,
            match.width,
            match.height,
            match.site,
            target.as_posix(),
        )
        if self._hash_pictures:
            with target.open("rb") as file:
                self._temp_hash_list[hashlib.sha256(file.read()).hexdigest()] = target.as_posix()
            self._temp_hash_list[image_hash] = replaced.as_posix()
        return True

    def _booru_scan_start(self, *, folder: Path) -> None:
        """Run `--booru-scan` on `folder` and save what we found, even when the scan stops early."""
        if self._booru is None:
            self._logger.error("--booru-scan needs a settings.ini (-f) with [BOORU] ENABLED = true and a [DANBOORU] or [AIBOORU] login.")
            sys.exit(1)
        if folder.is_dir() is False:
            self._logger.error("The --booru-scan path you provided is not a folder. -> %s", folder)
            sys.exit(1)

        if self._hash_pictures:
            self._hash_database_load()
        try:
            self._booru_scan(folder=folder)
        finally:
            # Always save, a Ctrl+C should not throw away what we searched or moved.
            if self._hash_pictures:
                self._hash_database_save()
            self._booru.save()
        self._logger.info("Finished the booru scan...")

    def _booru_scan(self, *, folder: Path) -> None:
        """Search Danbooru and AIBooru for each image in `folder`, moving AI art and swapping in bigger copies.

        Searched images are remembered in `boorudatabase.json`, and a stopped scan picks up where it left off.

        Parameters
        ----------
        folder : :class:`Path`
            The folder to scan, without its sub-folders.

        """
        images: list[Path] = [file for file in folder.iterdir() if file.is_file() and file.name.lower().endswith(self._file_types)]
        self._logger.info("Found %s images to search for in %s...", len(images), folder.as_posix())
        for count, image in enumerate(images, start=1):
            if count % 25 == 0:
                self._logger.info("Searched %s of %s images...", count, len(images))
            try:
                with image.open("rb") as file:
                    image_hash: str = hashlib.sha256(file.read()).hexdigest()
                with Image.open(image) as picture:
                    size: tuple[int, int] = picture.size
            except (OSError, UnidentifiedImageError) as e:
                self._logger.warning("We failed to open %s | Exception: %s", image.name, e)
                continue

            output_dir: Optional[Path] = self._booru_check(image=image, image_hash=image_hash, output_dir=folder, size=size)
            if output_dir is None or output_dir == folder:
                continue

            target: Path = self._free_path(output_dir, image)
            try:
                shutil.move(image.as_posix(), target.as_posix())
            except OSError as e:
                self._logger.exception("We encountered an error moving %s.", image.name, exc_info=e)
                continue
            self._logger.info("Moved %s | %s >> %s", image.name, folder.as_posix(), output_dir.as_posix())
            if self._hash_pictures:
                self._temp_hash_list[image_hash] = target.as_posix()


if __name__ == "__main__":
    ImageSorter().start()
