"""Exercise the production Qt shell, result views and ordered real-log analysis offline."""
import argparse
import contextlib
import hashlib
import json
import os
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop, Qt, QTimer
from PySide6.QtWidgets import QApplication, QDialog, QTabWidget

from data.ReplaySession import ReplaySession, display_result
from window.QtDesktop import DesktopWindow, configure_application

_application = None


def application():
    global _application
    _application = QApplication.instance() or QApplication([])
    configure_application(_application)
    return _application


@contextmanager
def checked_callbacks():
    """PySide delivers exceptions from slots to sys.excepthook outside unittest."""
    errors = []
    def capture(kind, value, trace):
        errors.append(value)
    with patch.object(sys, 'excepthook', capture):
        yield
    if errors:
        raise RuntimeError('Qt callback failed') from errors[0]


def check_shell():
    from window.QtSettings import AnnounceDialog, LicenseDialog, SettingsDialog, load_desktop_config
    app = application()
    with tempfile.TemporaryDirectory() as folder, checked_callbacks():
        config = load_desktop_config(Path(folder) / 'config.ini')
        shell = DesktopWindow(config, services=False)
        shell.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        shell.show()
        shell.nav[1].click()
        assert shell.pages.currentIndex() == 1
        shell.nav[0].click()
        for dialog in (LicenseDialog(shell), SettingsDialog(config, shell), AnnounceDialog('测试公告', shell)):
            dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
            dialog.show()
            app.processEvents()
            assert not dialog.grab().isNull()
            dialog.reject()
        assert shell.history.rowCount() == 0 and not shell.busy
        shell.close()
        shell.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    return {'mainWindow': 'opened', 'settings': 'opened', 'license': 'opened', 'announcement': 'opened'}


def exercise_view(view, snapshot):
    from window.QtTimeline import action_icon
    app = QApplication.instance()
    assert view.team_table.model().rowCount() == len(snapshot.statDict)
    for i in range(view.tabs.count()):
        view.tabs.setCurrentIndex(i)
    pages = 0
    channel_efficiencies = []
    channel_counts = []
    for name, entry in snapshot.occResult.items():
        assert view.open_player(name)
        assert view.personal_dashboard is not None
        general = entry['result'].get('skill', {}).get('general', {})
        replay = entry['result'].get('replay', {})
        if replay and view.personal_timeline is not None:
            canvas = view.personal_timeline.canvas
            for kind, label, records in canvas.lanes:
                if kind == 'cd':
                    assert not action_icon(records[0].icon).isNull(), (label, records[0].icon)
            for key, label in (('hxpyCasts', '回雪飘摇'), ('zwjtCasts', '醉舞九天')):
                if key in replay:
                    casts = replay[key]
                    marks = [m for m in canvas.marks if m.track == label and m.lane == '引导']
                    assert [(m.start, m.end, m.ticks) for m in marks] == [
                        (c['start'] - replay['startTime'], c['end'] - replay['startTime'], c['ticks'])
                        for c in casts]
                    channel_counts.append({'skill': label, 'casts': sum(not c.get('partial') for c in casts),
                                           'openAtStart': sum(bool(c.get('partial')) for c in casts),
                                           'ticks': sum(c['ticks'] for c in casts),
                                           'zeroTicks': sum(c['ticks'] == 0 for c in casts)})
        if entry.get('occ') in ('5h', '6h') and 'efficiencyNonGcd' in general:
            gcd, combat = general['efficiency'], general['efficiencyNonGcd']
            assert 0 <= gcd <= combat <= 1, (entry['occ'], gcd, combat)
            channel_efficiencies.append({'occ': entry['occ'], 'gcd': gcd, 'combat': combat})
        pages += 1
        # Release the previous player's lazily-built tables and timeline.
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()
    assert not view.grab().isNull()
    return {'teamRows': len(snapshot.statDict), 'battleTabs': view.tabs.count(),
            'personalReports': len(snapshot.occResult), 'personalDashboardsVisited': pages,
            'channelEfficiencies': channel_efficiencies, 'channels': channel_counts}


def check_result_views(actor):
    from window.QtResults import BattleView
    application()
    snapshot = display_result(actor) if hasattr(actor, 'bld') else actor
    with checked_callbacks():
        view = BattleView(snapshot)
        view.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        view.resize(1000, 660)
        view.show()
        try:
            return exercise_view(view, snapshot)
        finally:
            view.close()
            view.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def verify_group(baseline, group, log_dir):
    from tools.ValidateCleanupReplays import baseline_differences, summarize
    from tools.ValidateLuoyang import make_config
    from window.QtResults import BattleView
    cases = json.loads(baseline.read_text('utf-8'))[group]
    expected = {item['file']: item for item in cases}
    results = []

    class VerifiedSession(ReplaySession):
        def analyse(self, path, config):
            case = expected[path.name]
            with path.open('rb') as stream:
                assert hashlib.file_digest(stream, 'sha256').hexdigest() == case['sha256']
            start = len(self.uploadData)
            actor = super().analyse(path, config)
            assert actor is not None
            local = [dict(row, id=i) for i, row in enumerate(self.uploadData[start:])]
            actual = summarize(actor, SimpleNamespace(uploadData=local))
            diff = baseline_differences(actor, actual, case['result'], case['sha256'], baseline)
            if diff:
                raise AssertionError(f'{path.name}: 基线差异 {", ".join(diff)}')
            results.append({'file': path.name, 'sha256': case['sha256'], 'boss': actual['boss'],
                            'win': actual['win'], 'personalUploads': actual['personalUploads']})
            return actor

    app = application()
    shell = DesktopWindow(make_config(True), services=False, session=VerifiedSession())
    shell.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    shell.show()
    loop = QEventLoop()
    shell.batchFinished.connect(loop.quit)
    pulses = []
    pulse = QTimer()
    pulse.setInterval(250)
    pulse.timeout.connect(lambda: pulses.append(True))
    pulse.start()
    try:
        with checked_callbacks():
            shell.enqueue_files([log_dir/item['file'] for item in cases])
            loop.exec()
            pulse.stop()
            assert not shell.failures, shell.failures
            assert [r['file'] for r in results] == [r['file'] for r in cases]
            assert shell.history.rowCount() == len(cases) and pulses
            for i, snapshot in enumerate(shell.results):
                dialog = shell.open_result(i)
                view = dialog.findChild(BattleView)
                results[i]['ui'] = exercise_view(view, snapshot)
                dialog.close()
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            shell.nav[1].click()
            assert shell.summary.rowCount() > 0
            app.processEvents()
            return {'group': group, 'frozen': bool(getattr(sys, 'frozen', False)),
                    'cases': results, 'eventLoopTicks':len(pulses), 'matchesBaseline':True}
    finally:
        pulse.stop()
        shell.close()
        shell.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def verify_library(log_dir, pattern, player, output):
    """Exercise directory discovery, row selection, disk persistence and cold reopen."""
    from window.QtResults import BattleView
    from window.QtSettings import load_desktop_config
    from PySide6.QtCore import QItemSelectionModel
    from tools.Preload import read_rate_cache
    from PySide6.QtTest import QTest
    app = application()
    paths = sorted(log_dir.resolve().glob(pattern))
    if not paths:
        raise ValueError('没有匹配的实录。')
    def until(check):
        from time import monotonic
        limit = monotonic() + 60
        while not check():
            if monotonic() >= limit:
                raise TimeoutError('等待目录发现超时')
            QTest.qWait(20)
    def finish_batch(shell, action):
        loop = QEventLoop()
        shell.batchFinished.connect(loop.quit)
        action()
        if shell.busy:
            loop.exec()
        shell.batchFinished.disconnect(loop.quit)
        assert not shell.failures, shell.failures
    results = []
    with tempfile.TemporaryDirectory() as temporary, checked_callbacks():
        ini = Path(temporary)/'config.ini'
        config = load_desktop_config(ini)
        config.saveSettings({'general':{'basepath':str(log_dir.resolve()),'mask':1},
                             **{h:{'active':1} for h in ('lingsu','lijing','xiangzhi','yunchang','butian')}})
        for cached in (False, True):
            shell = DesktopWindow(load_desktop_config(ini), services=False, discover=True)
            shell.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
            shell.show()
            try:
                until(lambda: shell.folder is not None or shell.failures)
                assert not shell.failures, shell.failures
                assert all(p in shell.catalog_rows for p in paths)
                assert all((p in shell.saved) == cached for p in paths)
                selector = shell.history.selectionModel()
                selector.clearSelection()
                for path in paths:
                    selector.select(shell.history.model().index(shell.catalog_rows[path], 0),
                                    QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
                if cached:
                    with patch.object(shell.session, 'analyse', side_effect=AssertionError('缓存命中仍启动了解析器')):
                        finish_batch(shell, shell.open_selected)
                    assert not shell.session.uploadData
                else:
                    shell.rate_edition, shell.rates = read_rate_cache()
                    finish_batch(shell, shell.open_selected)
                assert len(shell.results) == len(paths)
                for i, (path, snapshot) in enumerate(zip(shell.paths, shell.results)):
                    names = [name for name in snapshot.occResult if name == player or name.split('·')[0] == player]
                    assert len(names) == 1
                    dialog = shell.open_result(i)
                    view = dialog.findChild(BattleView)
                    ui = exercise_view(view, snapshot)
                    assert view.open_player(names[0])
                    app.processEvents()
                    if cached and i == 0:
                        assert dialog.grab().save(str(output/'个人复盘.png'))
                        view.tabs.setCurrentIndex(next(j for j in range(view.tabs.count())
                                                       if view.tabs.tabText(j)=='时间轴'))
                        app.processEvents()
                        assert dialog.grab().save(str(output/'整场时间轴.png'))
                        for occ, filename in (('5h', '云裳个人复盘.png'), ('6h', '补天个人复盘.png')):
                            healer = next((n for n, e in snapshot.occResult.items() if e.get('occ') == occ), None)
                            if healer:
                                assert view.open_player(healer)
                                app.processEvents()
                                assert dialog.grab().save(str(output/filename))
                    row = next(r for r in snapshot.statDict if r['name'] == names[0])
                    tracked = next((r['dps'] for r in snapshot.combatTracker['rdps']['player'].values()
                                    if r.get('name') == names[0]), None)
                    result = dict(file=path.name, boss=snapshot.bossAnalyseName, win=snapshot.win, ui=ui,
                                  rdps=int(tracked) if tracked is not None else None, equipment=row.get('equip'),
                                  rankEdition=snapshot.rankEdition, logsRank=snapshot.displayRanks.get(names[0]),
                                  rankedPlayers=sum(any('percent' in metric for metric in ranks.values())
                                                    for ranks in snapshot.displayRanks.values()))
                    if cached:
                        assert results[i] == result
                    else:
                        results.append(result)
                    dialog.close()
                    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            finally:
                shell.close()
                shell.deleteLater()
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    return {'cases':results,'frozen':bool(getattr(sys,'frozen',False)),'network':'disabled',
            'reopenedWithoutParsing':len(results), 'uploadsOnReopen':0}


def verify_loot_preview(game):
    """Check the frozen Qt -> loopback HTTP -> SQLite -> browser session path on a fresh profile."""
    from http.cookiejar import CookieJar
    import socket
    from urllib.request import build_opener, HTTPCookieProcessor, ProxyHandler, Request
    from ConfigTools import Config
    from data import LootClient
    from window.QtLootRates import LootDialog

    if not LootClient.preview_mode():
        raise ValueError('掉落联调验收需要本地复测包')
    connect = socket.socket.connect

    def local_only(sock, address):
        if address[0] != '127.0.0.1':
            raise AssertionError('External connection disabled')
        return connect(sock, address)

    app = application()
    with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, LOCALAPPDATA=folder), \
            patch.object(socket.socket, 'connect', local_only), checked_callbacks(), \
            patch('window.QtLootRates.QDesktopServices.openUrl', return_value=True) as browser:
        settings = Config(Path(folder) / 'config.ini', offline=True)
        settings.item['general']['jx3path'] = str(game)
        dialog = LootDialog(settings)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        dialog.show()
        try:
            def click(button):
                assert button.isEnabled(), dialog.status.text()
                button.click()
                dialog.pool.waitForDone()
                app.processEvents()
                assert dialog.job is None and '失败' not in dialog.status.text(), dialog.status.text()

            click(dialog.scan_button)
            count = len(dialog.records['battles'])
            click(dialog.send_button)
            assert dialog.records is None and count
            click(dialog.stats_button)
            page, ticket = browser.call_args.args[0].toString().split('#')
            assert page == LootClient.origin() + '/loot/'
            http = build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar()))
            with http.open(page, timeout=10) as html:
                assert '本地复测' in html.read().decode('utf8')
            for name in ('loot-rates.js', 'loot-rates.css', 'loot-icons.webp'):
                with http.open(LootClient.origin() + '/static/' + name, timeout=10) as asset:
                    assert asset.read(1)
            body = json.dumps({'ticket': ticket}).encode()
            with http.open(Request(page + 'session', body, {'Content-Type': 'application/json'}), timeout=10) as response:
                assert json.load(response)['expires'] > 0
            with http.open(page + 'stats?map=835&boss=1', timeout=10) as response:
                assert json.load(response)['items']
            return {'cases': [{'battles': count}], 'frozen': bool(getattr(sys, 'frozen', False)),
                    'network': 'loopback', 'upload': 'temporary database'}
        finally:
            dialog.close()
            from importlib import import_module
            import_module('tools.PreviewLootRates').close_embedded()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--validate-desktop', action='store_true')
    parser.add_argument('--baseline', type=Path)
    parser.add_argument('--group', choices=['normal', 'heroic13', 'heroic14','library','loot'], required=True)
    parser.add_argument('--pattern')
    parser.add_argument('--player')
    parser.add_argument('--log-dir', type=Path, required=True)
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    if args.group == 'loot':
        result = verify_loot_preview(args.log_dir)
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
        return
    with patch('socket.socket.connect', side_effect=AssertionError('Network disabled')), \
            patch('urllib.request.urlopen', side_effect=AssertionError('HTTP disabled')), \
            open(os.devnull, 'w') as sink, contextlib.redirect_stdout(sink):
        if args.group == 'library':
            if not args.pattern or not args.player:
                parser.error('library 验收需要 --pattern 与 --player')
            args.report.parent.mkdir(parents=True, exist_ok=True)
            result = verify_library(args.log_dir, args.pattern, args.player, args.report.parent)
        else:
            if not args.baseline:
                parser.error('基线对照需要 --baseline')
            result = verify_group(args.baseline, args.group, args.log_dir)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f"{args.group}: {len(result['cases'])} desktop replays passed")


if __name__ == '__main__':
    main()
