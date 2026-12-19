A simple script to automating sorting of an ongoing library of pictures.

Simply hit `enter` on any prompt you want to use "default" setting, otherwise enter `"y"`

Run the script, by default you will get prompts for settings.
1. Would you like to separate Wallpaper sized pictures into their own folder? 'y/N' (default: N)
2. Would you like the search to recursive? 'y/N' (default: N)
3. Would you like to check for duplicate images? 'y/N' (default: N)
4. Source Directory of the images.
5. Destination Directory - *(note- This is where the folder's will be created if they do not exists)*

It will do basic `256 hash comparison` of images and store the hash and file directory of the image to a json file for reference.

Each image goes to the first folder that matches, top to bottom:

| Resolution Name/ Folder Name | Matches |
|------------------------------------|------------------------|
| Wallpapers | Wider than `SCALE_FACTOR` (width / height), when `SORT = true` |
| Phone Res | Taller than `PHONE_SCALE_FACTOR` (height / width, default 1.7) |
| Low Res  | Fits inside 1440 x 900 |
| Mid Res | Fits inside 1920 x 1440 |
| High Res | Fits inside 2560 x 1600 |
| UHD Res | Fits inside 3840 x 2160 |
| UHDP Res | Fits inside 9000 x 9000, or anything bigger |

Portrait images are compared the same way as landscape ones, eg. 1200 x 1800 and 1800 x 1200 both go into Mid Res.

What happens to duplicate images is set by `DUPLICATES` in `settings.ini`:
- `prompt` asks before deleting them, all at once if there are 5 or more. When run from cron it acts like `review`.
- `review` moves them into `<SOURCE>/Duplicates` for you to look over.
- `delete` deletes them.
- `keep` leaves them where they are.

## Install
```bash
python3 -m venv .venv
.venv/bin/pip install -e .
```

## Danbooru and AIBooru search
Set `ENABLED = true` under `[BOORU]` in `settings.ini` and add a `[DANBOORU]` and/or `[AIBOORU]` login.
The API key needs the `iqdb_queries:create` and `iqdb_queries:show` permissions. Each image takes about 2.5 seconds.

Each image we sort is searched on Danbooru and AIBooru with a 512px copy:
- If AIBooru has it and Danbooru doesn't (Danbooru bans AI art), the image moves into `AI_DIR`. AI images never get a
  bigger copy.
- If Danbooru has a bigger copy, it downloads into `<DESTINATION>/Upgrades`.
    - If it's the same picture, the bigger copy replaces the image and the old one moves into `Upgrades/Replaced`.
    - If it might be a crop or an edit, it stays in `Upgrades` for you to look over.

Results are saved in `boorudatabase.json` next to `settings.ini`, and an image is only searched once.

To search a folder you already have without sorting it:
```bash
python3 src/ImageSorter.py -f settings.ini --booru-scan "/path/to/Low Res"
```
If the scan gets stopped, it picks up where it left off next time.

## Real-life photo check
Set `ENABLED = true` under `[REAL_LIFE]` in `settings.ini` and set `PERSON_DIR`. Set `SCENERY_DIR` too if you want
scenery photos kept apart from people.

It needs the CPU build of PyTorch and open_clip, from the `real_life` extra. Install it with PyTorch's CPU index,
otherwise pip pulls the CUDA build of torch (about 3 GB more) and a `torchvision` that doesn't match:
```bash
.venv/bin/pip install -e ".[real_life]" --index-url https://download.pytorch.org/whl/cpu --extra-index-url https://pypi.org/simple
```
The CLIP model (ViT-L-14, about 1.7 GB) downloads into `models/` next to `settings.ini` the first time an image is
checked. It uses about 2-3 GB of memory while running.

Images with no booru match get a real-life score from 0 to 1:
- `REAL_MIN` (0.9) or higher: photos of people move to `PERSON_DIR`, other photos to `SCENERY_DIR`.
- `REVIEW_MIN` (0.3) up to `REAL_MIN`: moves to `REVIEW_DIR` for you to look over (default
  `<DESTINATION>/Real Life Review`).
- Below `REVIEW_MIN`: counted as art and sorted as usual.

Tested on 3,573 hand sorted images, 0.9 caught 56 of 118 photos and only 2 of 3,455 art images (both painted scenery).
Only 3 photos scored under 0.3.
