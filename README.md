# Turtle World Prototype

This is a dependency-free Python website prototype for a turtle and tortoise art world.

Right now the focus is the visual experience:

- a large scrollable open world
- 50 turtle and tortoise species in the preview
- hand-drawn SVG creatures rendered locally in the page
- leg, head, and shell animation so they feel like they are actually walking instead of gliding

## Run it locally

```bash
cd "/Users/justin.nguyen/Desktop/video for codex launch"
python3 app.py
```

Then open:

```text
http://localhost:8000
```

## Preview Modes

If there is no saved data yet, the homepage automatically shows a 50-species preview.

You can also force larger previews:

```text
http://localhost:8000/?preview=50
http://localhost:8000/?preview=150
```

## Notes

- The page is still served from the same simple Python backend.
- Existing Instagram/job-matching routes are still available under the hood, but the homepage is now focused on the turtle/tortoise world first.
- The preview uses 50 distinct species before repeating.
