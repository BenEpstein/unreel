"""A link's media for the benchmark, fetched by unreel itself as a save of that link fetches it."""

import os
import shutil
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import accuracy
from unreel import fetch, machine
from unreel import settings as settings_module
from unreel.job import wait_for_turn
from unreel.machine import lower_priority_to, unwind_on_sigterm
from unreel.model import screen, words
from unreel.model.guard import Job
from unreel.settings import Settings
from unreel.source import source_for
from unreel.store import Failure, Record

SUFFIX = ".mp4"


@contextmanager
def holding_the_turn[J: Job](record: Record, kind: type[J]) -> Iterator[J]:
    """A job of a throwaway record that holds the turn, at a save's priority and headroom."""
    unwind_on_sigterm()
    lower_priority_to(settings_module.NICENESS)
    with machine.announce("benchmark", record.settings.library, fetch=record.id):
        for folder in (record.folder, record.scratch):
            if folder.exists():
                shutil.rmtree(folder)
            folder.mkdir(parents=True)
        turn = wait_for_turn(record)
        try:
            job = kind(record, time.monotonic() + record.settings.job_time_limit_s, turn)
            job.wait_for_headroom()
            yield job
        finally:
            os.close(turn)
            for folder in (record.folder, record.scratch):
                shutil.rmtree(folder)


@contextmanager
def fetched(settings: Settings, link: str) -> Iterator[Path]:
    """The audio and the video a save reads, in one file. unreel's fetch keeps the Instagram pace, the block stamp
    and the control reel. Copied streams with no date or muxer version in the file: the same streams, the same bytes.
    """
    record = Record(replace(settings, library=settings.benchmark_library), source_for(link).id)
    try:
        with holding_the_turn(record, Job) as job:
            found = fetch.info(job, link, record.scratch)
            if (said := found.get("duration")) is not None:
                words.refuse_too_long(job, said, "the link")
            audio, video = (
                fetch.media(job, record.scratch, words.download_format(fetch.page_site(found))),
                fetch.video(job, record.scratch, screen.download_format(job.settings.screen_max_side)),
            )
            both = record.scratch / f"both{SUFFIX}"
            muxed = job.run(
                [
                    shutil.which("ffmpeg") or sys.exit(accuracy.FULL_FFMPEG_MISSING),
                    "-v",
                    "error",
                    "-i",
                    video,
                    "-i",
                    audio,
                    "-map",
                    "0:v:0",
                    "-map",
                    "1:a:0",
                    "-c",
                    "copy",
                    "-map_metadata",
                    "-1",
                    "-fflags",
                    "+bitexact",
                    both,
                ],
                record.scratch / "both",
            )
            if muxed.code:
                raise SystemExit(f"ffmpeg cannot put {link}'s streams in one file: {muxed.err.strip()[-300:]}")
            yield both
    except Failure as failure:
        raise SystemExit(f"unreel cannot fetch {link}: {failure.reason}: {failure.detail}") from failure
