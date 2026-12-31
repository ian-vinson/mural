# The format of wallpapers made with Mural

A wallpaper is one folder with a `mural.json`, a picture or video, and a small picture of it for the Library:

```
evening-hills/
├── mural.json
├── evening-hills.png
└── thumbnail.jpg
```

Mural keeps them in `~/.local/share/mural/creations`. A folder you made by hand works in there too. Nothing from
Wallpaper Engine is needed, and nothing in a wallpaper is ever run.

## An example

```json
{
  "mural-format": 1,
  "id": "5b0c2f0e-6a53-4c0e-9a57-2f6f1c1f7e11",
  "name": "Evening Hills",
  "creator": "Mira",
  "tags": ["Nature", "Calm"],
  "age-rating": "Everyone",
  "type": "picture",
  "file": "evening-hills.png",
  "thumbnail": "thumbnail.jpg",
  "look": {
    "size": "fill",
    "zoom": 112,
    "saturation": 115
  },
  "needs": []
}
```

Check your folder, or an exported file, with:

```
mural-cli create check evening-hills
```

It lists every mistake in plain words, and ends with 0 if there are none.

## The fields

| Field | What it is |
|---|---|
| `mural-format` | The version of this format, now 1. Needed |
| `id` | A random UUID in small letters, for example from `uuidgen`. Another wallpaper needs another one. Needed |
| `name` | Up to 200 letters in one line. Needed |
| `creator` | The same, but can be left out |
| `tags` | Up to 30 texts of up to 50 letters each |
| `age-rating` | `Everyone`, `Questionable` or `Mature`. Needed |
| `type` | `picture` or `video`. Needed |
| `file` | The name of the picture (PNG, JPG, WebP, GIF, BMP) or video (MP4, M4V, MOV, WebM, MKV, AVI). Needed |
| `thumbnail` | The name of a small picture. Without it, the Library makes one itself |
| `look` | How it's shown, see below. Only what differs from the default |
| `needs` | What Mural must know to show it. Nothing yet, so always `[]` |

Files are only names, never paths, and a picture can have up to 16384 pixels on each side.

## The look

| Field | Values | Default |
|---|---|---|
| `size` | `automatic`, `fill` (the screen), `fit` (show everything), `stretch` or `original` | `automatic` |
| `x`, `y` | 0 to 100: 0 is the left or top edge, 50 the middle, 100 the right or bottom edge | 50 |
| `zoom` | 10 to 1000 percent | 100 |
| `flip-x`, `flip-y` | `true` or `false` | `false` |
| `speed` | 5 to 1000 percent | 100 |
| `volume` | 0 to 100 percent | 100 |
| `muted` | `true` or `false` | `false` |
| `repeat` | `false`: a video stops at its last picture | `true` |
| `brightness`, `contrast`, `saturation` | 0 to 400 percent | 100 |
| `hue` | -180 to 180 degrees | 0 |
| `border` | A colour like `#203040`, where the wallpaper doesn't reach | black |

Whoever uses the wallpaper can still change all of this for each monitor.

## The `.mural` file

"Export" makes an ordinary zip file of `mural.json`, the picture or video and the thumbnail, without folders. Mural
refuses a file with more than 20 files or 2 GB, with folders, links, paths or a password, with anything besides
pictures and videos, or whose pictures and videos aren't what their endings say.

## Later versions

Effects and layers will come later. A wallpaper that has them will name them in `needs`. A Mural that doesn't know
them then says it has to be updated, instead of showing the wallpaper wrong. Fields that Mural doesn't know are
ignored, and they are lost when the wallpaper is saved in the Create tab.

The name `places` is kept free for named places in a picture, such as "ground" or "seat". Nothing reads it yet, and
how a place is described isn't decided. Please don't use the name for anything else.
