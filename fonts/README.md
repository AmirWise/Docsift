# Custom fonts

Put `.ttf` or `.otf` files in this folder and restart Docsift. They're
registered with Qt at startup and the first family found becomes the UI font.

If there is more than one font here, pick one in `settings.json`:

```json
{
  "font_family": "Inter",
  "font_size": 10
}
```

The family name is what the font reports about itself, not the file name.
Leave `font_family` empty to fall back to the first font in this folder, or to
the system font if the folder is empty.

Some free fonts that look good in this UI: Inter, IBM Plex Sans, Source Sans 3,
Manrope. A separate folder can be used by setting the `DOCSIFT_FONTS`
environment variable.

Variable fonts work as long as your Qt build supports them (PySide6 ≥ 6.7 does).
