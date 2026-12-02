"""Sequential offline analysis with equipment continuity across encounters."""
from pathlib import Path
from types import SimpleNamespace

from MainWindow import MainWindow


# One unit per completed phase. Reading also reports its measured percentage.
REPLAY_STAGES = ('读取日志', '识别战斗信息', '分析战斗事件', '汇总战斗统计', '分析心法', '整理复盘结果')


class AnalysisCancelled(Exception):
    """Cooperative cancellation between parser updates and analysis stages."""


def display_result(actor):
    """Keep processed views and shared upload anchors, release raw event streams."""
    from data.PersonalTimeline import build_personal_timelines
    from data.DisplayRanks import desktop_percentiles, refresh_personal_percentiles
    from data.RecountWriteback import encounter_identity
    metrics = ('rhps', 'hps', 'ohps', 'rdps', 'ndps', 'mrdps', 'mndps', 'rdpsStatus')
    result = SimpleNamespace(
        bossAnalyseName=actor.bossAnalyseName, mapDetail=actor.mapDetail,
        server=actor.bld.info.server, timestamp=actor.bld.info.battleTime,
        panelFingerprint=getattr(actor.bld.info, 'panelFingerprint', ()),
        recountIdentity=encounter_identity(actor.bld.info),
        startTime=actor.startTime, finalTime=actor.finalTime, battleTime=actor.battleTime,
        personalTimelines=build_personal_timelines(actor),
        win=actor.win, statDict=actor.statDict, occResult=actor.occResult,
        equipmentSourceNotes=getattr(actor, 'equipmentSourceNotes', {}),
        playerNames={key: value.name for key, value in actor.bld.info.player.items()},
        detail=actor.detail, bh=actor.bh, attributeStatus=actor.attributeStatus,
        potList=[list(p) if len(p) >= 7 else [*p, 0] for p in actor.potList],
        combatTracker={name: getattr(actor.combatTracker, name) for name in metrics},
    )
    for name in ('marginal', 'thps', 'thpsCustom', 'healingIntervals'):
        if hasattr(actor.combatTracker, name):
            result.combatTracker[name] = getattr(actor.combatTracker, name)
    result.rankEdition = getattr(actor.window, 'rate_edition', -1)
    result.displayRanks = desktop_percentiles(result, actor.window.stat_percent)
    if actor.window.stat_percent:
        refresh_personal_percentiles(result,actor.window.stat_percent)
        result.rankSchema = 2
    return result


class ReplaySession(MainWindow):
    def __init__(self, notice=None):
        super().__init__(notice)
        self.playerEquipment = {}
        self.playerEquipmentAnalysed = {}
        self.playerEquipmentOwners = {}
        self.equipmentTableCache = {}
        self.lastBld = None
        self.stat_percent = {}
        self.cancel_requested = lambda: False
        self.recount_requested = lambda info: False

    def checkpoint(self):
        if self.cancel_requested():
            raise AnalysisCancelled()

    def setNotice(self, update):
        self.checkpoint()
        super().setNotice(update)

    def analyse(self, path, config, *, recount_only=False):
        """Return a completed actor, or None for a partial encounter."""
        from data.BattleLogData import BattleLogData
        from replayer.ActorReplayPro import ActorProReplayer

        path = Path(path)
        bld = BattleLogData(self)
        if path.suffix.lower() != '.jcl':
            raise ValueError('请选择团队工具生成的 JCL 战斗记录。')
        bld.loadFromJcl(str(path))
        if not bld.log:
            raise ValueError('文件中没有可分析的战斗事件。')
        if self.lastBld is not None:
            bld.merge(self.lastBld)

        # Actor analysis can update equipment and enqueue personal results before
        # the final stage succeeds. A failed log must not leak into the next one.
        previous = (self.playerEquipment.copy(), self.playerEquipmentAnalysed.copy(),
                    self.playerEquipmentOwners.copy())
        queued = len(self.uploadData)
        key = str(path)
        try:
            self.setNotice({'replayStage': '识别战斗信息'})
            actor = ActorProReplayer(config, [key, 0, 1], '', {key: bld}, self)
            if actor.FirstStageAnalysis() == 1:
                raise ValueError('日志缺少复盘所需的战斗信息。')
            self.setNotice({'replayStage': '分析战斗事件'})
            actor.SecondStageAnalysis()
            if not actor.available:
                self.lastBld = bld
                return None
            self.setNotice({'replayStage': '汇总战斗统计'})
            actor.collectRecountCredits = recount_only or self.recount_requested(bld.info)
            actor.ThirdStageAnalysis()
            if not recount_only:
                self.setNotice({'replayStage': '分析心法'})
                actor.OccAnalysis()
                self.checkpoint()
                if actor.upload:
                    actor.prepareUpload()
        except Exception:
            self.playerEquipment, self.playerEquipmentAnalysed, self.playerEquipmentOwners = previous
            del self.uploadData[queued:]
            raise
        self.lastBld = None
        return actor
