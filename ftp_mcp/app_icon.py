"""Transfer arrows for the executable file. The tray uses the live window icon."""
import struct


def icon_bitmap():
    # A 32-bit, bottom-up Windows icon. Each design pixel covers 2x2 pixels.
    rows = (
        "...##########...",
        ".##############.",
        ".##############.",
        "##########W#####",
        "##########WW####",
        "###WWWWWWWWWW###",
        "##########WW####",
        "##########W#####",
        "#####W##########",
        "####WW##########",
        "###WWWWWWWWWW###",
        "####WW##########",
        "#####W##########",
        ".##############.",
        ".##############.",
        "...##########...",
    )
    colors = {".": bytes(4), "#": bytes((104,111,8,255)), "W": bytes((255,)*4)}
    pixels = b"".join(colors[c]*2 for row in reversed(rows) for _ in range(2) for c in row)
    header = struct.pack("<IIIHHIIIIII",40,32,64,1,32,0,len(pixels),0,0,0,0)
    return header + pixels + bytes(32*4)


def ico_file():
    data = icon_bitmap()
    return struct.pack("<HHHBBBBHHII",0,1,1,32,32,0,0,1,32,len(data),22) + data
