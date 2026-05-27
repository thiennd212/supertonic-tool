"""Backwards-compat CLI wrapper. Delegates to video_dub module."""
import runpy
if __name__ == "__main__":
    runpy.run_module("video_dub", run_name="__main__")
