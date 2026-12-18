"""SA400 single-sided mechanism with a virtual clock, no real sleeps.

Shugart SA400 OEM manual (Sep 1978), figures 3–5:
https://retrocmp.de/fdd/shugart/400/SA400_OEM_Manual_Sep78_OCR.pdf#page=13
"""

from .drive_mechanics import SingleHeadMechanism
from .northstar_board import NorthStarBoard


class SA400Board(SingleHeadMechanism, NorthStarBoard):
    model = "SA400"
    track_count = 35
    step_ms = 40
    load_ms = 75
    access_ms = 50
