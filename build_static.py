from pathlib import Path

import app


ROOT = Path(__file__).resolve().parent


def main():
    html = app.render_homepage(preview_count=50)
    (ROOT / "index.html").write_text(html, encoding="utf-8")


if __name__ == "__main__":
    main()
