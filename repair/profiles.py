"""Profiles for supported repair workflows and their saved evidence."""

from enum import IntEnum


class RepairProfile(IntEnum):
    HINT_DEMO = 1
    PLAYER_REPORT = 2
