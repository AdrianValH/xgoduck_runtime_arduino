#!/usr/bin/env python3
"""Make a printable A4 page with one 150 mm marker. Needs opencv-python-headless and Pillow."""
import argparse
from pathlib import Path

import cv2
from PIL import Image, ImageDraw, ImageFont

DPI = 300
MARKER_MM = 150


def px(mm):
    return round(mm * DPI / 25.4)


def page(marker_id):
    image = Image.new('L', (px(210), px(297)), 255)
    code = cv2.aruco.generateImageMarker(cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50), marker_id, px(MARKER_MM))
    image.paste(Image.fromarray(code), (px(30), px(40)))
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(px(6))
    draw.text((px(105), px(222)), f'Ducky marker {marker_id}  -  this side up', font=font, fill=0, anchor='mm')
    draw.line((px(55), px(245), px(155), px(245)), fill=0, width=px(.5))
    for x in (55, 155):
        draw.line((px(x), px(241), px(x), px(249)), fill=0, width=px(.5))
    draw.text((px(105), px(256)), 'This line must measure 100 mm. If not, print at 100% / actual size.',
              font=ImageFont.load_default(px(4)), fill=0, anchor='mm')
    return image


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('marker_id', type=int, choices=range(50), metavar='0-49')
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    page(args.marker_id).save(args.output, resolution=DPI)
