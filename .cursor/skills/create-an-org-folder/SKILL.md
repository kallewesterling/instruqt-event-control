---
name: create-an-org-folder
description: Brands instruqt-event-control for an organization with an org folder of its own - org.json, logos, staff email domains, a colour theme with optional fonts, games and screen defaults - and validates it. Use when the user wants their own logo, colours, fonts or theme on the board, wants to hide their staff from the board, or asks about org.json.
---

# Create an org folder

An org folder holds everything specific to the people running events. It lives **outside this repo** (logos,
photos and licensed fonts must never be committed here), for example next to it as `../my-org`.

```
Progress:
- [ ] 1. Copy the example
- [ ] 2. org.json
- [ ] 3. A theme
- [ ] 4. Games (optional)
- [ ] 5. Validate and look at it
```

## 1. Copy

```bash
cp -R examples/lanternfish-labs ../my-org
```

## 2. org.json

Every key is optional. Paths are relative to the folder.

| Key | Is |
| --- | --- |
| `name` | Shown where there's no logo |
| `logo`, `logoLight` | The logo on dark themes, and on light ones. SVG, about 220 × 32 |
| `mark` | A square mark for the dashboard rail and the browser tab; must read at 16 px |
| `staffDomains` | Email domains of the org's own people, kept off the board, like `["my-org.com"]` |
| `themes` | `[{"id": "sea", "label": "Sea", "css": "themes/sea.css"}]` |
| `theme` | What a new screen starts with: `<id>-dark` or `<id>-light`, or a built-in (`slate-dark`, `high-contrast-light`, ...) |
| `game` | The game a new CTF scores by default |
| `screen` | A new CTF's screen: `teamLabel` (`\n` for a line break), `team` (`name`, `role`, `image`), `partner`, `links` (`join`, `survey`) |

## 3. Theme

A theme is a CSS file setting the page's colour tokens for `<id>-dark` and `<id>-light`. Start from
`examples/lanternfish-labs/themes/abyss.css`; the full token list, with the defaults, is the first `:root` block
of `ctf-leaderboard.html` (`--bg`, `--text`, `--accent`, `--glow-a`...). Leave out what you don't change.

Fonts: put the files in `assets/fonts/` and add to the theme

```css
@font-face { font-family: "Brand Sans"; src: url(../assets/fonts/brand-sans.woff2) format("woff2"); }
:root { --sans: "Brand Sans", system-ui, sans-serif; }
```

Check the font's licence allows serving it from a laptop to a browser; most commercial licences say who may.

Keep contrast readable on the room's screen: light text on `--bg` in dark mode, dark text in light mode, and
`--on-bright` is the text colour on top of `--accent`.

## 4. Games

Put extra games in `games/<name>.json`; one named like a built-in replaces it. The format, and what the lab must
print, are in the `write-a-scorable-lab` skill and the README's "Games".

## 5. Validate and look

```bash
python3 org.py check ../my-org        # exits 1 on errors; --json for a list
CTF_DB=$(mktemp -d)/ctf.db python3 serve.py --org ../my-org --port 8123 --no-open
```

Open `http://localhost:8123/c/riptide-demo/` (the board) and add `?view=dashboard`; switch between dark and
light in the dashboard's theme menu. Real events then run with `EVENT_CONTROL_ORG=../my-org` or `--org ../my-org`.

If the folder goes into version control, use a private repository, and leave out fonts whose licence doesn't
allow it.
