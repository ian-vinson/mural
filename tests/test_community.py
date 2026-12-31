# tests/test_community.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""The tabs, and the Community tab without a service."""

from __future__ import annotations

import re
import socket

import pytest
from PySide6.QtWidgets import QAbstractButton, QLabel, QLineEdit

from mural.gui import community_tab, mainwindow
from mural.gui.library_tab import LibraryTab
from mural.gui.platform_tab import PlatformTab
from mural.utils import openrgb, workshop


def _view_menu(here):
    menu = next(a.menu() for a in here.menuBar().actions() if a.text() == "&View")
    return menu.actions()


def test_order_and_keys(window):
    here = window(None)
    names = ["Library", "Create", "Playlist", "Community", "Settings"]
    assert [here._tabs.tabText(i) for i in range(here._tabs.count())] == names
    actions = _view_menu(here)
    assert [a.text().replace("&", "") for a in actions] == names
    assert [a.shortcut().toString() for a in actions] == [f"Ctrl+{n}" for n in range(1, 6)]
    pages = (here._library_tab, here._create_tab, here._playlist_tab, here._community_tab, here._settings_tab)
    for at, (action, page) in enumerate(zip(actions, pages, strict=True)):
        action.trigger()
        assert here._stack.currentWidget() is page and here._tabs.currentIndex() == at
        assert here._splitter.widget(1).isHidden() is (at != 0)


def test_no_server_is_contacted(window, monkeypatch):
    def network(*_args, **_more):
        raise AssertionError("the Community tab used the network")

    monkeypatch.setattr(PlatformTab, "__init__", network)
    monkeypatch.setattr(socket, "getaddrinfo", network)
    monkeypatch.setattr(socket, "create_connection", network)
    monkeypatch.setattr(openrgb, "is_available", lambda: False)  # asks this PC, for the Settings
    here = window(None)
    here._switch_tab(mainwindow.COMMUNITY)
    here.show()
    assert here._community_tab.title.text() == "Community isn't open yet"
    assert not here._community_tab.findChildren(QLineEdit)


def test_buttons(window, monkeypatch):
    opened = []
    monkeypatch.setattr(workshop, "open_page", lambda item="": opened.append(item) or True)
    here = window(None)
    here._switch_tab(mainwindow.COMMUNITY)
    buttons = here._community_tab.buttons
    assert list(buttons) == ["Open Steam Workshop", "Make a Wallpaper"]
    buttons["Open Steam Workshop"].click()
    assert opened == [""]
    buttons["Make a Wallpaper"].click()
    assert here._stack.currentIndex() == mainwindow.CREATE


@pytest.mark.parametrize("is_open", [False, True])
def test_nobody_reads_platform(window, monkeypatch, is_open):
    """With the browser too, which still works when it's switched on."""
    monkeypatch.setattr(community_tab, "IS_OPEN", is_open)
    here = window(None)
    assert isinstance(here._community_tab, PlatformTab) is is_open
    said = [w.text() for kind in (QLabel, QAbstractButton) for w in here.findChildren(kind)]
    said += [w.placeholderText() for w in here.findChildren(QLineEdit)]
    said += [a.text() for menu in here.menuBar().actions() for a in menu.menu().actions()]
    assert not [text for text in said if re.search("platform", text, re.IGNORECASE)]


def test_the_workshop_can_be_opened_without_an_item():
    assert LibraryTab.open_workshop.__defaults__ == ("",)
