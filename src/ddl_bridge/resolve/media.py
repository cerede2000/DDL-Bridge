"""Ce qui prouve qu'un contenu est une vidéo : ses premiers octets."""

from __future__ import annotations


def magic_is_video(body: bytes) -> bool:
    return (
        body[4:8] == b"ftyp"
        or body.startswith(b"\x1a\x45\xdf\xa3")  # Matroska / WebM
        or (body.startswith(b"RIFF") and body[8:11] == b"AVI")
        or (len(body) > 188 and body[0] == 0x47 and body[188] == 0x47)  # MPEG-TS
    )
