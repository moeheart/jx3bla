"""Time one uncached desktop replay locally. Run with python -m tools.ProfileReplay FILE.jcl."""
import argparse
import contextlib
import cProfile
import json
import os
import socket
import tempfile
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

from data.ReplayLibrary import ReplayLibrary, fingerprint, signature
from data.ReplaySession import ReplaySession, display_result
from replayer.ActorReplayPro import ActorProReplayer
from tools.Preload import read_rate_cache
from tools.ValidateLuoyang import make_config


def measure(path, profile_path=None):
    config = make_config(healers=True)
    stages = {}

    def notice(update):
        if 'replayStage' in update:
            stages[update['replayStage']] = perf_counter()

    session = ReplaySession(notice)
    profiler = cProfile.Profile() if profile_path else None
    original_third_stage = ActorProReplayer.ThirdStageAnalysis

    def third_stage(actor):
        return profiler.runcall(original_third_stage, actor)

    profiling = (patch.object(ActorProReplayer, 'ThirdStageAnalysis', third_stage)
                 if profiler else contextlib.nullcontext())
    with tempfile.TemporaryDirectory() as tmp, open(os.devnull, 'w') as sink, \
            contextlib.redirect_stdout(sink), \
            patch.object(socket.socket, 'connect', side_effect=AssertionError('Network disabled')):
        session.rate_edition, session.stat_percent = read_rate_cache()
        library = ReplayLibrary(Path(tmp) / 'replays.sqlite3')
        stages['读取日志'] = perf_counter()
        with profiling:
            actor = session.analyse(path, config)
        if actor is None:
            raise ValueError('A completed fight is required.')
        stages['整理复盘结果'] = perf_counter()
        result = display_result(actor)
        stages['写本地缓存'] = perf_counter()
        library.save(path, fingerprint(path), signature(config), result, session)
        finish = perf_counter()
    if profiler:
        profiler.dump_stats(str(profile_path))
    times = list(stages.values()) + [finish]
    return {'file': path.name, 'events': len(actor.bld.log), 'players': len(actor.bld.info.player),
            'seconds': {name: round(times[i + 1] - times[i], 4) for i, name in enumerate(stages)},
            'total': round(finish - times[0], 4)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('jcl', type=Path)
    parser.add_argument('--profile', type=Path, help='write cProfile data for the combat tracker stage')
    parser.add_argument('--skip-marginal-work', action='store_true',
                        help='timing control: skip same-provider splits and per-hit marginal accounting')
    args = parser.parse_args()
    with contextlib.ExitStack() as controls:
        if args.skip_marginal_work:
            from replayer.CombatTracker import BoostCounter
            controls.enter_context(patch.object(BoostCounter, 'localEffectShares', staticmethod(lambda *args: {})))
            controls.enter_context(patch.object(BoostCounter, 'recordMarginalHit', lambda *args: None))
        report = measure(args.jcl.resolve(), args.profile)
    if args.skip_marginal_work:
        report['control'] = 'skip-marginal-work'
    print(json.dumps(report, ensure_ascii=False))
