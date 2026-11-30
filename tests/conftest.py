"""Shared test setup."""

import gc

import pytest


@pytest.fixture(autouse=True)
def _collect_garbage_on_the_main_thread():
    """Tk objects left by a test must be freed on the main thread: if the garbage
    collector frees them later on a background thread (a controller or simulator thread
    in another test), Tcl aborts the process ("Windows fatal exception 0x80000003")."""
    yield
    gc.collect()
