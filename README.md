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

"Fits inside" compares the image's long side to the first number and its short side to the second, so a portrait
sorts like its landscape twin (a 1200 x 1800 and a 1800 x 1200 both go to Mid Res).

Once finished a prompt will appear to delete duplicate images; if 5 or more duplicate images it will prompt for bulk delete. Otherwise it will prompt for each image deletion.

## Danbooru and AIBooru search
Turn it on with `ENABLED = true` under `[BOORU]` in `settings.ini`, and add a `[DANBOORU]` and or `[AIBOORU]` login.
The API key needs the `iqdb_queries:create` and `iqdb_queries:show` permissions. Each image takes about 2.5 seconds.

For each image we sort, Danbooru and AIBooru are searched with a 512px copy of the image:
- **An AIBooru match** (and no Danbooru match, since Danbooru bans AI art) moves into `AI_DIR` to be cleared out.
  AI images never get a bigger copy.
- **A bigger copy** on Danbooru downloads into `<DESTINATION>/Upgrades`.
    - When the bigger copy is the same picture, it takes the image's place and the image moves into `Upgrades/Replaced`.
    - When it may be a crop or an edit, it stays in `Upgrades` for you to look over.

The results are remembered in `boorudatabase.json`, next to `settings.ini`. An image is only searched once.

To search a folder you already have, without sorting anything:
```bash
python3 src/ImageSorter.py -f settings.ini --booru-scan "/path/to/Low Res"
```
A stopped scan picks up where it left off.

## Real-life photo check
Turn it on with `ENABLED = true` under `[REAL_LIFE]` in `settings.ini`, and set `PERSON_DIR` (and `SCENERY_DIR`).
It needs PyTorch's CPU build and open_clip. Install `torch` and `torchvision` together from the CPU index, or
open_clip pulls a `torchvision` that doesn't match:
```bash
.venv/bin/pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu
.venv/bin/pip install open_clip_torch
```
The CLIP model (ViT-L-14, about 1.7 GB) downloads into `models/` next to `settings.ini` the first time an image is
checked. It needs about 2-3 GB of memory while it runs.

Each image no booru has a match for gets a real-life score from 0 to 1:
- **`REAL_MIN` (0.9) or higher**: a photo of a person moves to `PERSON_DIR`, any other photo to `SCENERY_DIR`.
- **From `REVIEW_MIN` (0.3) up to `REAL_MIN`**: the image moves to `REVIEW_DIR` for you to look over.
- **Below `REVIEW_MIN`**: the image is art and sorts as usual.

Checked against 3,573 images sorted by hand, 0.9 moved 56 of 118 photos and 2 of 3,455 art images (painted
scenery), and only 3 photos scored under 0.3.