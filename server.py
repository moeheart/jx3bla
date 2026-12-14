# coding:utf-8
from flask import Flask, Request, current_app, render_template, url_for, request, redirect, session, make_response, jsonify, abort
from flask import request    
from flask import make_response,Response
from flask_cors import CORS
import gzip
import io
import urllib
import json
import re
import pymysql
import random
import time
import gc
import urllib.request
import hashlib
import configparser
import os
import traceback
import math
import stat
import tempfile
from contextvars import ContextVar
from threading import Lock
from werkzeug.utils import cached_property
from Constants import *

from tools.Functions import *
from tools.Names import *
from equip.AttributeDisplay import AttributeDisplay
from tools.painter import XiangZhiPainter
from replayer.ReplayerBase import RankCalculator
from serverFunc.UpdateReplayRank import (MIN_RANK_CLIENT_BY_GAME_EDITION, RANK_MAP_IDS,
                                         RANK_GAME_EDITIONS, isReplayRankEligible)
from serverFunc.CombinedUpload import read_combined_upload
from serverFunc.Bandwidth import BLOCK, PacedInput, pace_responses
from serverFunc.LootRates import api as loot_rates
from tools.RecordQuality import (get_record_quality, is_metric_rank_eligible, quality_level,
                                load_record_quality, invalidate_quality_cache, is_valid_rank, parse_statistics)
from tools.OfficialRdps import missing_healer_rdps, official_rdps_map, ranking_quality, recover_healer_rdps
from tools.ReplayRevision import revision_change
from tools.Rank import percentile_rank
from tools.HealingRank import (PANEL_HPS_REVISION, RHPS_MODEL_REVISION, axis_group, healing_group,
                               healing_revision_change, panel_group, stored_web_metrics, window_group)
from tools.THPSConfig import THPS_MODEL_REVISION

version = EDITION
ip = "127.0.0.1" # IP
announcement = "全新的DPS统计已出炉，大家可以关注一下，看一下各门派的表现~"


class BattleLogRequest(Request):
    @cached_property
    def stream(self):
        return io.BufferedReader(PacedInput(super().stream), buffer_size=BLOCK)

    @property
    def max_form_memory_size(self):
        # Flask <3.1 does not read MAX_FORM_MEMORY_SIZE itself. Werkzeug's
        # 500 KB default otherwise rejects real combined replays before the
        # upload handler runs, despite our configured 200 MiB request limit.
        return current_app.config["MAX_FORM_MEMORY_SIZE"]


app = Flask(__name__)
app.register_blueprint(loot_rates)
app.request_class = BattleLogRequest
app.wsgi_app = pace_responses(app.wsgi_app)
CORS(app)
app.config['JSON_AS_ASCII'] = False
app.config['MAX_CONTENT_LENGTH'] = 200 * 1024 * 1024
app.config['MAX_FORM_MEMORY_SIZE'] = 200 * 1024 * 1024
app.ad = AttributeDisplay()

# 数据库的屎山
STAT_ID = {"score": 3, "rhps": 18, "hps": 20, "rdps": 22, "ndps": 24, "mrdps": 26, "mndps": 28}
RANK_ID = {"score": 17, "rhps": 19, "hps": 21, "rdps": 23, "ndps": 25, "mrdps": 27, "mndps": 29}

_statistics_undo = ContextVar("statistics_undo", default=None)


def _atomic_write_statistics(path, contents):
    """Publish a complete file while retaining an existing file's permissions."""
    mode = stat.S_IMODE(os.stat(path).st_mode) if os.path.exists(path) else 0o644
    descriptor, temporary = tempfile.mkstemp(prefix=".statistics-", dir=os.path.dirname(path))
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(contents)
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _write_statistics(path, contents):
    """Preserve overwritten raw data until the enclosing upload commits."""
    journal = _statistics_undo.get()
    if journal is not None and path not in journal:
        try:
            with open(path, "rb") as stream:
                journal[path] = stream.read()
        except FileNotFoundError:
            journal[path] = None
    _atomic_write_statistics(path, contents.encode("utf-8"))
    invalidate_quality_cache(path)


def _rollback_statistics():
    for path, previous in reversed(list((_statistics_undo.get() or {}).items())):
        if previous is None:
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass
        else:
            _atomic_write_statistics(path, previous)
        invalidate_quality_cache(path)

def Response_headers(content):
    resp = Response(content)    
    resp.headers['Access-Control-Allow-Origin'] = '*'    
    return resp
    
@app.route('/getAnnouncement', methods=['GET'])
def getAnnouncement():
    edition = request.args.get('edition')
    if parseEdition(edition) < 0:
        return jsonify({"available": 0})
    db = pymysql.connect(host=ip, user=app.dbname, password=app.dbpwd, database="jx3bla", port=3306, charset='utf8')
    cursor = db.cursor()
    try:
        cursor.execute("SELECT * FROM PreloadInfo;")
        dataDict = dict(cursor.fetchall())
        dataDict["url"] = dataDict["updateurl"]
        snapshot = _load_percentiles(cursor, dataDict.get("rateEdition", "0"))
        dataDict["rateEdition"] = snapshot.edition
    finally:
        db.close()
    return jsonify(dataDict)

def _require_local_maintenance():
    # The release operator connects over SSH. Nginx sets forwarding headers on
    # public requests, even though its connection to Flask is also loopback.
    if request.remote_addr not in ('127.0.0.1', '::1') or any(
            header in request.headers for header in
            ('Forwarded', 'X-Forwarded-For', 'X-Forwarded-Proto', 'X-Real-IP', 'Origin', 'Sec-Fetch-Site')):
        abort(403)


@app.route('/setAnnouncement', methods=['POST'])
def setAnnouncement():
    _require_local_maintenance()
    try:
        fields = json.loads(request.form['jdata'])
        data = {key: fields[key] for key in ('version', 'announcement', 'updateurl')}
        if not all(isinstance(value, str) and value.strip() for value in data.values()):
            abort(400)
        if not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', data['version']):
            abort(400)
        link = urllib.parse.urlsplit(data['updateurl'])
        if link.scheme != 'https' or not link.hostname or link.username or link.password:
            abort(400)
    except (KeyError, TypeError, ValueError):
        abort(400)
    db = pymysql.connect(host=ip, user=app.dbname, password=app.dbpwd, database="jx3bla", port=3306, charset='utf8')
    try:
        cursor = db.cursor()
        for key, value in data.items():
            cursor.execute("DELETE FROM PreloadInfo WHERE datakey = %s", (key,))
            cursor.execute("INSERT INTO PreloadInfo VALUES (%s, %s)", (key, value))
        db.commit()
    finally:
        db.close()
    return jsonify({'result': 'success'})

@app.route('/getAttribute', methods=['POST'])
def getAttribute():
    '''
    远程获取属性，通过传入配装来获取属性.
    由于要一次获取多个玩家的配装，这个方法之后会废弃.
    '''
    jdata = json.loads(request.form.get('jdata'))
    print(jdata)
    equipStr = jdata["equipStr"]
    occ = jdata["occ"]
    res = app.ad.Display(equipStr, occ)
    return jsonify(res)

@app.route('/getGroupAttribute', methods=['POST'])
def getGroupAttribute():
    '''
    远程获取全团属性，通过传入团队的配装信息来获取属性.
    这个传入的方式与上面的方法不同.
    之后要对这个方法进行扩展，从而支持装备的缓存或者远程读取，这样属性计算会更精确.
    '''

    jdata = json.loads(request.form.get('jdata'))
    requests = jdata
    results = {}
    ad = AttributeDisplay()
    db = pymysql.connect(host=ip, user=app.dbname, password=app.dbpwd, database="jx3bla", port=3306, charset='utf8')
    cursor = db.cursor()

    for playerEquip in requests["players"]:
        if playerEquip["equipStr"] != "":  # 有装备
            results[playerEquip["id"]] = {}
            results[playerEquip["id"]]["base"] = ad.GetBaseAttrib(playerEquip["equipStr"], playerEquip["occ"])
            results[playerEquip["id"]]["panel"] = ad.GetPanelAttrib(playerEquip["equipStr"], playerEquip["occ"])
            results[playerEquip["id"]]["status"] = "success"
            # 记录当前的装备
            sql = '''DELETE FROM EquipmentInfo WHERE id="%s" and server="%s" and occ="%s";''' % (
                playerEquip["name"], playerEquip.get("server", "unknown"), playerEquip["occ"])
            cursor.execute(sql)
            sql = '''INSERT INTO EquipmentInfo VALUES ("%s", "%s", "%s", "%s", "%s", "%s", %d);''' % (
                playerEquip["name"], playerEquip.get("server", "unknown"), playerEquip["id"], playerEquip["occ"], playerEquip["equipStr"], playerEquip["score"], int(time.time()))
            cursor.execute(sql)
        else:  # 没有装备信息
            # 尝试从数据库读取
            sql = '''SELECT equip, score FROM EquipmentInfo WHERE id = "%s" AND server = "%s" and occ = "%s";''' % (
                playerEquip["name"], playerEquip.get("server", "unknown"), playerEquip["occ"])
            cursor.execute(sql)
            result = cursor.fetchall()
            if result:
                results[playerEquip["id"]] = {}
                equipStr = result[0][0]
                results[playerEquip["id"]]["status"] = "cached"
                results[playerEquip["id"]]["equipStr"] = equipStr
                results[playerEquip["id"]]["score"] = result[0][1]
                results[playerEquip["id"]]["base"] = ad.GetBaseAttrib(equipStr, playerEquip["occ"])
                results[playerEquip["id"]]["panel"] = ad.GetPanelAttrib(equipStr, playerEquip["occ"])
            else:
                results[playerEquip["id"]] = {}
                results[playerEquip["id"]]["status"] = "notfound"

    db.commit()
    db.close()
    return jsonify(results)

class _Percentiles(dict):
    def __init__(self, edition):
        super().__init__()
        self.edition = str(edition)
        self._downloads = {}
        self._download_lock = Lock()

    def desktop_download(self, compressed):
        # Published snapshots are immutable. Serialize once without holding the
        # database refresh lock. Never remove history used by web replay/rank.
        with self._download_lock:
            if compressed not in self._downloads:
                if False not in self._downloads:
                    data = {}
                    for key, sample in self.items():
                        parts = key.split("-")
                        if (len(parts) == 6 and parts[1] in RANK_MAP_IDS
                                and parts[-1] in RANK_GAME_EDITIONS):
                            data[key] = sample
                    if not data:
                        # Leave the last good desktop cache intact during initial publication.
                        abort(503, description="No published desktop percentiles.")
                    raw = json.dumps({"result": "success", "rateEdition": self.edition, "data": data},
                                     ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                    self._downloads[False] = (raw, hashlib.sha256(raw).hexdigest())
                if compressed:
                    body = gzip.compress(self._downloads[False][0], compresslevel=6, mtime=0)
                    self._downloads[True] = (body, hashlib.sha256(body).hexdigest())
            return self._downloads[compressed]


_percentile_lock = Lock()
app.percent_data = _Percentiles("0")


def _load_percentiles(cursor, expected=None):
    # Concurrent requests may already have started older DB snapshots.
    with _percentile_lock:
        current = app.percent_data
        if expected is not None and int(current.edition) >= int(expected):
            return current
        cursor.execute("SELECT v.edition, p.name, p.number, p.records FROM "
                       "(SELECT COALESCE(MAX(datavalue), '0') AS edition FROM PreloadInfo "
                       "WHERE datakey = 'rateEdition') v LEFT JOIN ReplayProStatRank p ON 1=1")
        rows = cursor.fetchall()
        snapshot = _Percentiles(rows[0][0])
        if int(snapshot.edition) < int(current.edition):
            return current
        for _, key, number, values in rows:
            if key is not None:
                snapshot[key] = {"num": number, "value": values}
        app.percent_data = snapshot
        return snapshot


def _percentile_snapshot(force=False):
    db = pymysql.connect(host=ip, user=app.dbname, password=app.dbpwd, database="jx3bla", port=3306, charset="utf8mb4")
    try:
        cursor = db.cursor()
        expected = None
        if not force:
            cursor.execute("SELECT datavalue FROM PreloadInfo WHERE datakey = 'rateEdition'")
            row = cursor.fetchone()
            expected = row[0] if row else "0"
        return _load_percentiles(cursor, expected)
    finally:
        db.close()


def _published_percentiles():
    """Web workers may miss the publisher's notification. Pin a published generation per request."""
    current = app.percent_data
    return _percentile_snapshot() if isinstance(current, _Percentiles) else current


@app.route('/getPercentInfo', methods=['GET'])
def getPercentInfo():
    snapshot = _percentile_snapshot()
    compressed = request.accept_encodings["gzip"] > 0
    body, etag = snapshot.desktop_download(compressed)
    response = Response(body, mimetype="application/json")
    if compressed:
        response.headers["Content-Encoding"] = "gzip"
    response.vary.add("Accept-Encoding")
    response.cache_control.no_cache = True
    response.set_etag(etag)
    return response.make_conditional(request)


@app.route('/refreshRateData', methods=['GET', 'POST'])
def refreshRateData():
    _require_local_maintenance()
    _percentile_snapshot(force=True)
    return jsonify({"result": "success"})


@app.route('/getUuid', methods=['POST'])
def getUuid():
    mac = request.form.get('mac')
    userip = request.remote_addr
    intTime = int(time.time())
    
    hashStr = mac + ip + str(intTime)
    uuid = hashlib.md5(hashStr.encode(encoding="utf-8")).hexdigest()
    
    db = pymysql.connect(host=ip, user=app.dbname, password=app.dbpwd, database="jx3bla", port=3306, charset='utf8')
    cursor = db.cursor()
    
    sql = '''INSERT INTO UserInfo VALUES ("%s", "%s", "%s", "%s", %d, %d, %d, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0);'''%(uuid, "", mac, userip, intTime, 0, 0)
    cursor.execute(sql)
    
    db.commit()
    db.close()
    
    return jsonify({'uuid': uuid})
    
@app.route('/setUserId', methods=['POST'])
def setUserId():
    uuid = request.form.get('uuid')
    id = request.form.get('id')
    
    db = pymysql.connect(host=ip, user=app.dbname, password=app.dbpwd, database="jx3bla", port=3306, charset='utf8')
    cursor = db.cursor()
    
    sql = '''SELECT * from UserInfo WHERE uuid = "%s"'''%(uuid)
    cursor.execute(sql)
    result = cursor.fetchall()
    
    sql = '''SELECT * from UserInfo WHERE id = "%s"'''%(id)
    cursor.execute(sql)
    result2 = cursor.fetchall()
    
    if result:
    
        if result[0][1] != "":
            db.close()
            return jsonify({'result': 'hasuuid'})
        elif result2:
            db.close()
            return jsonify({'result': 'dupid'})
        else:
            sql = """UPDATE UserInfo SET id="%s" WHERE uuid="%s";"""%(id, uuid)
            cursor.execute(sql)
            db.commit()
            db.close()
            return jsonify({'result': 'success'})
    else:
        db.close()
        return jsonify({'result': 'nouuid'})
        

@app.route('/getUserInfo', methods=['POST'])
def getUserInfo():
    uuid = request.form.get('uuid')
    
    db = pymysql.connect(host=ip, user=app.dbname, password=app.dbpwd, database="jx3bla", port=3306, charset='utf8')
    cursor = db.cursor()
    sql = '''SELECT * from UserInfo WHERE uuid = "%s"'''%(uuid)
    cursor.execute(sql)
    result = cursor.fetchall()
    
    response = {'exist': 0}
    
    if result:
        response["exist"] = 1
        response["item1"] = result[0][7]
        response["item2"] = result[0][8]
        response["item3"] = result[0][9]
        response["item4"] = result[0][10]
        response["exp"] = result[0][6]
        response["score"] = result[0][5]
        response["lvl"] = result[0][17]
        
    db.close()
    return jsonify(response)
    
    
@app.route('/userLvlup', methods=['POST'])
def userLvlup():
    uuid = request.form.get('uuid')
    
    db = pymysql.connect(host=ip, user=app.dbname, password=app.dbpwd, database="jx3bla", port=3306, charset='utf8')
    cursor = db.cursor()
    sql = '''SELECT * from UserInfo WHERE uuid = "%s"'''%(uuid)
    cursor.execute(sql)
    result = cursor.fetchall()
    
    response = {'result': "fail"}
    
    if result:
        lvl = result[0][17]
        exp = result[0][6]
        if exp >= LVLTABLE[lvl+1]:
            response["result"] = "success"
            item = [0, 0, 0, 0]
                
            response["info"] = ""
            
            sql = """UPDATE UserInfo SET item1=%d, item2=%d, item3=%d, item4=%d, lvl=%d WHERE uuid="%s";"""%(item[0], item[1], item[2], item[3], lvl+1, uuid)
            cursor.execute(sql)
    
    db.commit()
    db.close()
    return jsonify(response)

def receiveBattle(jdata, cursor):
    '''
    接收battle的json信息并进行入库处理.
    params:
    - jdata: json格式的battle信息.
    - cursor: 数据库操作的指针.
    '''
    server = jdata["server"]
    boss = jdata["boss"]
    battleDate = jdata["battledate"]
    mapName = jdata["mapdetail"]
    edition = jdata["edition"]
    hash = jdata["hash"]
    team = jdata.get("team", "")
    length = jdata.get("length", 0)
    statistics = json.dumps(jdata["statistics"], ensure_ascii=False)
    map = getIDFromMap(mapName)

    print("[Battle]", team, length, hash)

    response = {}

    if "win" not in jdata:
        jdata["win"] = 1

    win = int(jdata["win"])

    if "time" not in jdata:
        jdata["time"] = 0
    if "begintime" not in jdata:
        jdata["begintime"] = 0
    if "userid" not in jdata:
        jdata["userid"] = "unknown"

    submitTime = jdata["time"]
    battleTime = jdata["begintime"]
    gameEdition = getGameEditionFromTime(map, battleTime)
    userID = jdata["userid"]
    editionFull = parseEdition(edition)

    # 增加五个字段：editionfull INT, userid VARCHAR(32), battletime INT, submittime INT, instanceid VARCHAR(32)
    sql = '''SELECT * from ActorStat WHERE hash = "%s" FOR UPDATE''' % hash
    cursor.execute(sql)
    result = cursor.fetchall()
    previous_quality = load_record_quality("database/ActorStat/%s" % hash) if result else None
    incoming_quality = get_record_quality(jdata["statistics"])

    scoreSuccess = 1
    scoreAdd = 0

    dupID = 0

    mapid = getIDFromMap(mapName)
    if mapid in MAP_DICT_RECORD_LOGS and MAP_DICT_RECORD_LOGS[mapid]:
        mapDetail = mapid
        scoreAdd = MAP_DICT_RECORD_LOGS[mapid]
    else:
        scoreSuccess = 0
        response['scoreStatus'] = 'illegal'
        mapDetail = '0'

    if win == 0:
        scoreSuccess = 0
        response['scoreStatus'] = 'notwin'

    if result and result[0][6] == 1:
        sql = '''SELECT * from ScoreInfo WHERE reason LIKE "%%%s%%"''' % (hash)
        cursor.execute(sql)
        result2 = cursor.fetchall()
        if result2:
            scoreSuccess = 0
            response['scoreStatus'] = 'dupid'
        else:
            lastTime = result[0][10]
            if submitTime - lastTime > 180:
                scoreSuccess = 0
                response['scoreStatus'] = 'expire'

    if result:
        previous_level = 3 if previous_quality["status"] == "unavailable" else quality_level(previous_quality)
        incoming_level = quality_level(incoming_quality)
        quality_upgrade = incoming_level > previous_level and editionFull >= parseEdition(result[0][4])
        quality_repair = previous_quality["status"] == "unavailable" and incoming_quality["precise"] and editionFull >= parseEdition(result[0][4])
        analysis_change = revision_change(previous_quality, incoming_quality, mapName, boss,
                                          parseEdition(result[0][4]), editionFull)
        healing_change = healing_revision_change("database/ActorStat/%s" % hash, jdata["statistics"], mapName, boss)
        if incoming_level < previous_level or analysis_change == 'downgrade' or healing_change == 'downgrade':
            dupID = 1
        elif quality_upgrade or quality_repair or analysis_change == 'upgrade' or (
                healing_change == 'upgrade' and editionFull >= parseEdition(result[0][4])):
            pass
        elif result[0][13] == "" and team != "":
            print("Update team")
        elif parseEdition(result[0][4]) >= parseEdition(edition):
            dupID = 1
        else:
            print("Update edition")

    sql = '''SELECT * from UserInfo WHERE uuid = "%s"''' % (userID)
    cursor.execute(sql)
    result = cursor.fetchall()
    if not result or result[0][1] == "":
        scoreSuccess = 0
        response['scoreStatus'] = 'nologin'

    if scoreSuccess and scoreAdd > 0:
        sql = """UPDATE UserInfo SET score=%d, exp=%d WHERE uuid="%s";""" % (
        result[0][5] + scoreAdd, result[0][6] + scoreAdd, userID)
        cursor.execute(sql)

        sql = """INSERT INTO ScoreInfo VALUES ("", "%s", %d, "%s", %d)""" % (
            userID, int(time.time()), "提交战斗记录：%s" % hash, scoreAdd)
        cursor.execute(sql)

        response['scoreStatus'] = 'success'
        response['scoreAdd'] = scoreAdd

    if dupID:
        print("Find Duplicated")
        response['result'] = 'dupid'
        return response

    sql = '''DELETE FROM ActorStat WHERE hash = "%s"''' % hash
    cursor.execute(sql)

    _write_statistics("database/ActorStat/%s" % hash, str(statistics))

    sql = """INSERT INTO ActorStat VALUES ("%s", "%s", "%s", "%s", "%s", "%s", %d, %d, "%s", %d, %d, "", "%s", "%s", %d)""" % (
        server, boss, battleDate, mapDetail, edition, hash, win, editionFull, userID, battleTime, submitTime, gameEdition, team, length)
    cursor.execute(sql)

    del statistics

    response['result'] = 'success'

    if team == "":
        response['result'] = 'noteam'

    response['hash'] = hash
    return response


@app.route('/uploadActorData', methods=['POST'])
def uploadActorData():
    jdata = json.loads(request.form.get('jdata'))
    # print(jdata)

    db = pymysql.connect(host=ip, user=app.dbname, password=app.dbpwd, database="jx3bla", port=3306, charset='utf8')
    cursor = db.cursor()

    journal_token = _statistics_undo.set({})
    try:
        res = receiveBattle(jdata, cursor)
        db.commit()
    except Exception:
        try:
            _rollback_statistics()
        finally:
            db.rollback()
        traceback.print_exc()
        return jsonify({'result': 'fail'})
    finally:
        _statistics_undo.reset(journal_token)
        db.close()
    return jsonify(res)
    
def getRankFromKeys(value, occ, map, boss, name, key, gameEdition, percentiles=None):
    '''
    按key的格式，从数据库中找到对应的百分比排名.
    '''
    percent_key = "%s-%s-%s-%s-%s-%s" % (occ, map, boss, name, key, gameEdition)
    if percentiles is None:
        percentiles = app.percent_data
    entry = percentiles.get(percent_key)
    return percentile_rank(value, json.loads(entry["value"])) if entry is not None else -1

def receiveReplay(jdata, cursor, percentiles=None):
    '''
    接收replay的json信息并进行入库处理.
    params:
    - jdata: json格式的replay信息.
    - cursor: 数据库操作的指针.
    '''

    print("[UpdateReplay] Start")

    server = jdata["server"]
    id = jdata["id"]
    if "·" in id:
        server = id.split("·")[1]
        id = id.split("·")[0]
    score = jdata["score"]
    battleDate = jdata["battledate"]
    mapDetail = jdata["mapdetail"]
    boss = jdata["boss"]
    edition = jdata["edition"]
    hash = jdata["hash"]
    statistics = jdata["statistics"]
    incoming_quality = get_record_quality(statistics)
    public = jdata["public"]
    submitTime = jdata["submittime"]
    battleTime = jdata["battletime"]
    userID = jdata["userid"]
    editionFull = jdata["editionfull"]
    occ = jdata["occ"]
    replayedition = jdata["replayedition"]
    battleID = jdata.get("battleID", "")
    map = getIDFromMap(mapDetail)
    gameEdition = getGameEditionFromTime(map, battleTime)

    if editionFull <= parseEdition("8.1.1"):
        score *= 100


    # 性能问题不再计算，而且这个好像也没什么意义
    # print("[UpdateReplay] Step1")
    #
    # sql = '''SELECT score from ReplayProStat WHERE mapdetail = "%s" and boss = "%s" and occ = "%s" and editionfull >= %d and gameEdition = "%s"''' % (mapDetail, boss, occ, parseEdition("8.3.5"), gameEdition)
    # cursor.execute(sql)
    # result = cursor.fetchall()
    # num = 0
    # numOver = 0
    # for line in result:
    #     if line[0] == 0:
    #         continue
    #     num += 1
    #     if score > line[0]:
    #         numOver += 1
    # numSameOcc = num
    #
    # print("[UpdateReplay] Step2")

    # print(num, numOver)

    sql = '''SELECT shortID, public, editionfull, scoreRank from ReplayProStat WHERE hash = "%s" FOR UPDATE''' % hash
    cursor.execute(sql)
    result = cursor.fetchall()
    existing_short_id = None
    if result:
        existing_short_id = result[0][0]
        previous_quality = load_record_quality("database/ReplayProStat/%d" % existing_short_id)
        previous_level = 3 if previous_quality["status"] == "unavailable" else quality_level(previous_quality)
        incoming_level = quality_level(incoming_quality)
        quality_upgrade = incoming_level > previous_level and editionFull >= result[0][2]
        quality_repair = previous_quality["status"] == "unavailable" and incoming_quality["precise"] and editionFull >= result[0][2]
        analysis_change = revision_change(previous_quality, incoming_quality, mapDetail, boss,
                                          result[0][2], editionFull)
        healing_change = healing_revision_change("database/ReplayProStat/%d" % existing_short_id,
                                                 statistics, mapDetail, boss)
        downgrade = 'downgrade' in (healing_change, analysis_change)
        upgrade = (quality_upgrade or quality_repair or analysis_change == 'upgrade'
                   or (healing_change == 'upgrade' and editionFull >= result[0][2]))
        if incoming_level < previous_level or downgrade or (result[0][2] >= editionFull and (result[0][1] == 1 or public == 0) and not upgrade):
            print("Find Duplicated")
            shortID = result[0][0]
            scoreRank = result[0][3] if is_metric_rank_eligible(previous_quality, "score") else -1
            return {'result': 'dupid', 'num': 0, 'numOver': 0, 'shortID': shortID, 'scoreRank': scoreRank}
        else:
            print("Update edition")

    print("[UpdateReplay] Step3")

    sql = '''DELETE FROM ReplayProStat WHERE hash = "%s"''' % hash
    cursor.execute(sql)

    # Keep existing replay URLs stable when quality or client edition improves.
    shortID = existing_short_id
    if shortID is None:
        sql = '''SELECT * from ReplayProInfo WHERE dataname = "num" FOR UPDATE'''
        cursor.execute(sql)
        result = cursor.fetchall()
        shortID = result[0][2] + 1
        sql = """UPDATE ReplayProInfo SET datavalueint=%d WHERE dataname = "num";""" % shortID
        cursor.execute(sql)

    statistics["overall"]["shortID"] = shortID

    if official_rdps_map(mapDetail, gameEdition) and missing_healer_rdps(statistics):
        cursor.execute("SELECT mapdetail,boss,battletime,edition FROM ActorStat WHERE hash=%s LOCK IN SHARE MODE",
                       (battleID,))
        recovered = recover_healer_rdps(statistics, battleID, team_identity=cursor.fetchone())
        if recovered is not None:
            statistics["skill"]["general"]["rdps"] = recovered

    _write_statistics("database/ReplayProStat/%d" % shortID, json.dumps(statistics, ensure_ascii=False))

    if percentiles is None:
        percentiles = _published_percentiles()

    rank_quality = ranking_quality(statistics, mapDetail, gameEdition, quality=incoming_quality, battle_id=battleID)
    def metric_rank(metric, value):
        if not rank_quality["rankEligible"][metric]:
            return -1
        group = healing_group("stat", metric, statistics)
        return getRankFromKeys(value, occ, map, boss, group, metric, gameEdition, percentiles)

    scoreRank = -1 if score == -1 else metric_rank("score", score)
    rhps = statistics["skill"]["healer"].get("rhps", 0)
    rhpsRank = metric_rank("rhps", rhps)
    hps = statistics["skill"]["healer"].get("hps", 0)
    hpsRank = metric_rank("hps", hps)
    rdps = statistics["skill"]["general"].get("rdps", 0)
    rdpsRank = metric_rank("rdps", rdps)
    ndps = statistics["skill"]["general"].get("ndps", 0)
    ndpsRank = metric_rank("ndps", ndps)
    mrdps = statistics["skill"]["general"].get("mrdps", 0)
    mrdpsRank = metric_rank("mrdps", mrdps)
    mndps = statistics["skill"]["general"].get("mndps", 0)
    mndpsRank = metric_rank("mndps", mndps)
    hold = 1

    del statistics

    print("[UpdateReplay]", server, id, occ, score, battleDate, mapDetail, boss, hash, shortID, public, edition, editionFull, replayedition, userID, battleTime,
        submitTime, battleID, scoreRank, rhps, rhpsRank, hps, hpsRank, rdps, rdpsRank, ndps, ndpsRank, mrdps, mrdpsRank, mndps, mndpsRank, hold)

    sql = """INSERT INTO ReplayProStat VALUES ("%s", "%s", "%s", %.2f, "%s", "%s", "%s", "%s", %d, %d, "%s", %d, "%s", "%s", %d, %d, "%s",
%d, %.2f, %d, %.2f, %d, %.2f, %d, %.2f, %d, %.2f, %d, %.2f, %d, %d, "%s")""" % (
        server, id, occ, score, battleDate, mapDetail, boss, hash, shortID, public, edition, editionFull, replayedition, userID, battleTime,
        submitTime, battleID, scoreRank, rhps, rhpsRank, hps, hpsRank, rdps, rdpsRank, ndps, ndpsRank, mrdps, mrdpsRank, mndps, mndpsRank, hold, gameEdition)
    cursor.execute(sql)

    print("[UpdateReplay] Final")

    return {'result': 'success', 'num': 0, 'numOver': 0, 'shortID': shortID, 'scoreRank': scoreRank}

@app.route('/uploadReplayPro', methods=['POST'])
def uploadReplayPro():
    jdata = json.loads(request.form.get('jdata'))
    print("Starting uploadReplay...")
    db = pymysql.connect(host=ip, user=app.dbname, password=app.dbpwd, database="jx3bla", port=3306, charset='utf8')
    cursor = db.cursor()
    journal_token = _statistics_undo.set({})
    try:
        res = receiveReplay(jdata, cursor)
        db.commit()
    except Exception as e:
        try:
            _rollback_statistics()
        finally:
            db.rollback()
        traceback.print_exc()
        return jsonify({'result': 'fail', 'num': 0, 'numOver': 0, 'shortID': 0, 'scoreRank': 0})
    finally:
        _statistics_undo.reset(journal_token)
        db.close()
    print("UploadReplay complete!")
    return jsonify(res)

def _upload_processing_order(items):
    # Some older clients send the personal replay before the team statistics
    # needed to recover a healer's buff-only contribution. Keep response order.
    battles = {line["data"].get("hash") for line in items if line["type"] == "battle"}
    def after_battle(item):
        _, line = item
        if line["type"] != "replay":
            return False
        data = line["data"]
        return data.get("battleID") in battles and missing_healer_rdps(data.get("statistics"))
    return sorted(enumerate(items), key=after_battle)


@app.route('/uploadCombinedData', methods=['POST'])
def uploadCombinedData():
    jdata = read_combined_upload()
    groupRes = {"data": [], "status": "success"}
    response_order = []

    db = pymysql.connect(host=ip, user=app.dbname, password=app.dbpwd, database="jx3bla", port=3306, charset='utf8')
    cursor = db.cursor()
    # battleID = "0"
    journal_token = _statistics_undo.set({})
    try:
        percentiles = _published_percentiles()
        for index, line in _upload_processing_order(jdata["data"]):
            if line["type"] == "replay":
                # 单个复盘
                res = receiveReplay(line["data"], cursor, percentiles)
                res["id"] = line["id"]
                groupRes["data"].append(res)
                response_order.append(index)
            elif line["type"] == "battle":
                # 整场战斗的数据
                res = receiveBattle(line["data"], cursor)
                res["id"] = line["id"]
                groupRes["data"].append(res)
                response_order.append(index)
        db.commit()
    except Exception as e:
        try:
            _rollback_statistics()
        finally:
            db.rollback()
        traceback.print_exc()
        groupRes["status"] = "fail"
    finally:
        _statistics_undo.reset(journal_token)
        db.close()
    groupRes["data"] = [response for _, response in sorted(zip(response_order, groupRes["data"]))]
    return jsonify(groupRes)


@app.route('/showReplayPro.html', methods=['GET'])
def showReplayPro():
    identifier = request.args.get("id", "")
    if not identifier:
        return jsonify({"text": "结果未找到."})
    db = pymysql.connect(host=ip, user=app.dbname, password=app.dbpwd, database="jx3bla", port=3306, charset="utf8")
    try:
        cursor = db.cursor()
        columns = "SELECT shortID, public, occ, gameEdition FROM ReplayProStat "
        if identifier.isascii() and identifier.isdecimal() and len(identifier) <= 10:
            cursor.execute(columns + "WHERE shortID = %s OR hash = %s ORDER BY (shortID = %s) DESC LIMIT 1",
                           (int(identifier), identifier, int(identifier)))
        else:
            cursor.execute(columns + "WHERE hash = %s LIMIT 1", (identifier,))
        rows = cursor.fetchall()
    finally:
        db.close()
    if not rows:
        return jsonify({"text": "结果未找到."})
    short_id, public, occ, game_edition = rows[0]
    if not public:
        return jsonify({"text": "数据未公开."})
    if not occ or occ == "unknown":
        return jsonify({"text": "不支持的心法，请等待之后的版本更新."})
    with open("database/ReplayProStat/%d" % short_id, encoding="utf-8-sig") as stream:
        statistics = parse_statistics(stream.read())
    rank = RankCalculator(statistics, _published_percentiles(), game_edition).getRankFromStat(occ)
    return render_template("HealerReplay.html", raw=statistics, rank=rank, occ=occ, edition=EDITION,
                           healingGuideUrl=HEALING_GUIDE_URL)


@app.route('/getReplayPro', methods=['GET'])
def getReplayPro():
    identifier = request.args.get('id', '')
    db = pymysql.connect(host=ip, user=app.dbname, password=app.dbpwd, database="jx3bla", port=3306, charset='utf8')
    cursor = db.cursor()
    select = "SELECT shortID, public, replayedition, occ, battleID, gameEdition FROM ReplayProStat WHERE "
    if identifier.isascii() and identifier.isdigit() and len(identifier) <= 10:
        cursor.execute(select + "shortID=%s OR hash=%s ORDER BY (shortID=%s) DESC LIMIT 1",
                       (int(identifier), identifier, int(identifier)))
    else:
        cursor.execute(select + "hash=%s", (identifier,))
    result = cursor.fetchall()
    flag = 0
    if len(result) == 0:
        flag = 0
        text = "结果未找到."
    elif result[0][1] == 0:
        flag = 0
        text = "数据未公开."
    elif result[0][3] != "unknown":  # in ["xiangzhi", "lingsu", "lijingyidao", "butianjue", "yunchangxinjing"]:
        flag = 1
        occ = result[0][3]
        with open("database/ReplayProStat/%d" % result[0][0], "r", encoding="utf-8") as f:
            jResult = parse_statistics(f.read())
        text1 = json.dumps(jResult, ensure_ascii=False)
        rc = RankCalculator(jResult, _published_percentiles(), result[0][5], battle_id=result[0][4])
        rank = rc.getRankFromStat(occ)
        rankStr = json.dumps(rank)
        battleID = result[0][4]
        gameEdition = result[0][5]
        teammateInfo = {}
        if battleID != "" and battleID != "NULL":
            # 找出同场战斗的编号
            cursor.execute("SELECT id, shortID FROM ReplayProStat WHERE battleID=%s AND public=1", (battleID,))
            result2 = cursor.fetchall()
            for line in result2:
                teammateInfo[line[0]] = line[1]
        print('[TeammateInfo]', teammateInfo)
    else:
        flag = 0
        text = "不支持的心法，请等待之后的版本更新."
    db.close()
    if flag:
        quality = ranking_quality(jResult, jResult["overall"].get("map"), gameEdition, battle_id=battleID)
        return jsonify({'available': 1, 'text': "请求成功", 'raw': text1, 'rank': rankStr, 'teammate': str(teammateInfo), 'battleID': battleID, 'gameEdition': gameEdition, 'quality': quality})
    else:
        return jsonify({'available': 0, 'text': text})

@app.route('/getBattle', methods=['GET'])
def getBattle():
    hash = request.args.get('hash')
    db = pymysql.connect(host=ip, user=app.dbname, password=app.dbpwd, database="jx3bla", port=3306, charset='utf8')
    cursor = db.cursor()
    cursor.execute("SELECT server, boss, battleDate, mapDetail, edition, battleTime, submitTime, gameEdition "
                   "FROM ActorStat WHERE hash=%s", (hash,))
    result = cursor.fetchall()
    flag = 0
    if len(result) == 0:
        flag = 0
        text = "结果未找到."
    else:
        flag = 1
        with open("database/ActorStat/%s" % hash, "r", encoding="utf-8") as f:
            jResult = parse_statistics(f.read())
        act = jResult.get("act", {"available": 0})
    db.close()
    if flag:
        return jsonify({'available': 1, 'text': "请求成功", "act": act, "server": result[0][0], "boss": result[0][1],
                        "battleDate": result[0][2], "mapDetail": result[0][3], "edition": result[0][4],
                        "battleTime": result[0][5], "submitTime": result[0][6], "gameEdition": result[0][7], "quality": get_record_quality(jResult)})
    else:
        return jsonify({'available': 0, 'text': text})


def _finite_metric(value):
    try:
        return value is not None and not isinstance(value, bool) and math.isfinite(value)
    except TypeError:
        return False


def _replay_rank_quality(record):
    return load_record_quality("database/ReplayProStat/%d" % record[8],
                               (record[5], record[31], record[STAT_ID["rdps"]], record[16]))


def _map_id(name):
    return str(name) if str(name) in MAP_DICT else getIDFromMap(MAP_TRADITIONAL.get(name, name))


def _requested_edition(map_name, default="all"):
    """Keep explicit history queries, but default Luoyang boards to the active period."""
    edition = request.args.get("gameEdition")
    if edition:
        return edition
    map_id = _map_id(map_name)
    if map_id in RANK_MAP_IDS:
        return getGameEditionFromTime(map_id, time.time())
    return default


def _map_aliases(name):
    map_id = _map_id(name)
    if map_id == "未知":
        return (name,)
    aliases = {key for key, value in MAP_DICT_REVERSE.items() if value == map_id}
    aliases.update(key for key, canonical in MAP_TRADITIONAL.items() if getIDFromMap(canonical) == map_id)
    return tuple(sorted(aliases | {map_id}))


def _timing_rank(record, timing, percentiles, revision):
    if timing is None or not isReplayRankEligible(record):
        return -1
    map_id = _map_id(record[5])
    return getRankFromKeys(timing, record[2], map_id, record[6], axis_group(map_id, record[6], revision),
                           "thps", record[31], percentiles)


def _web_metrics(record):
    return stored_web_metrics("database/ReplayProStat/%d" % record[8], record[5], record[6], include_coverage=True)


def _replay_row(record, quality=None, percentiles=None, metrics=None):
    quality = quality if quality is not None else _replay_rank_quality(record)
    row = {"server": record[0], "id": record[1], "occ": record[2],
           "score": record[3], "edition": record[10], "gameEdition": record[31], "battleTime": record[14],
           "submitTime": record[15], "battleID": record[16], "shortID": record[8],
           "hold": record[30], "quality": quality}
    for metric in STAT_ID:
        row[metric] = record[STAT_ID[metric]]
        rank = record[RANK_ID[metric]]
        row[metric + "Rank"] = rank if quality["rankEligible"][metric] and is_valid_rank(rank) else -1
    timing, window, panel, inner, outer, complete, timing_revision = metrics if metrics is not None else _web_metrics(record)
    if complete is False:
        row["rhpsHealthCoverage"], row["rhpsRank"] = "absorbOnly", -1
    row["thps"], row["thpsRank"] = timing, _timing_rank(record, timing, percentiles, timing_revision)
    row["thpsRevision"] = timing_revision or None
    row["rhpsRevision"] = window or 1
    row["hpsRevision"] = panel or 1
    row["innerDps"], row["outerDps"] = inner, outer
    return row


def _summarize_replay_records(records, percentiles=None):
    """Keep every log, but aggregate only eligible finite values/ranks."""
    tables = {}
    for record in records:
        tables.setdefault(record[6], []).append(_replay_row(record, percentiles=percentiles))
    statistics = {}
    rank_statistics = {metric: {"overallSum": 0, "overallAverage": None,
                                "overallMaxSum": 0, "overallMaxAverage": None} for metric in (*RANK_ID, "thps")}
    maximum_scores = []
    average_scores = []
    for boss, rows in tables.items():
        scores = [row["score"] for row in rows if is_metric_rank_eligible(row["quality"], "score") and _finite_metric(row["score"]) and row["score"] != -1]
        statistics[boss] = {"highest": max(scores) if scores else None,
                            "average": roundCent(sum(scores) / len(scores)) if scores else None,
                            "num": len(rows), "eligibleNum": len(scores)}
        if scores:
            maximum_scores.append(max(scores))
            average_scores.append(sum(scores) / len(scores))
        for metric in rank_statistics:
            values = [row[metric + "Rank"] for row in rows if is_valid_rank(row[metric + "Rank"])]
            rank_statistics[metric][boss] = {"num": len(values), "sum": sum(values),
                                             "highest": max(values) if values else None,
                                             "average": sum(values) / len(values) if values else None}
    statistics["overall"] = {"highest": roundCent(sum(maximum_scores) / len(maximum_scores)) if maximum_scores else None,
                              "average": roundCent(sum(average_scores) / len(average_scores)) if average_scores else None,
                              "num": len(tables), "eligibleNum": len(maximum_scores)}
    for metric, summary in rank_statistics.items():
        averages = [summary[boss]["average"] for boss in tables if summary[boss]["num"]]
        maxima = [summary[boss]["highest"] for boss in tables if summary[boss]["num"]]
        summary["overallSum"] = sum(averages)
        summary["overallMaxSum"] = sum(maxima)
        summary["overallAverage"] = roundCent(sum(averages) / len(averages)) if averages else None
        summary["overallMaxAverage"] = roundCent(sum(maxima) / len(maxima)) if maxima else None
    return {"stat": statistics, "rank": rank_statistics, "table": tables}


def _player_history(cursor, server, player, aliases, edition, percentiles):
    sql = "SELECT * FROM ReplayProStat WHERE server=%s AND id=%s AND mapdetail IN %s AND public = 1"
    params = [server, player, aliases]
    if edition != "all":
        sql += " AND gameEdition=%s"
        params.append(edition)
    cursor.execute(sql, params)
    return _summarize_replay_records(cursor.fetchall(), percentiles)


@app.route('/getMultiPlayer', methods=['GET'])
def getMultiPlayer():
    server = request.args.get('server')
    ids = request.args.get('ids', '')
    map_name = request.args.get('map')
    game_edition = _requested_edition(map_name)
    db = pymysql.connect(host=ip, user=app.dbname, password=app.dbpwd, database="jx3bla", port=3306, charset='utf8')
    cursor = db.cursor()
    result = {"server": server}
    try:
        percentiles = _published_percentiles()
        aliases = _map_aliases(map_name)
        for player_id in ids.split():
            result[player_id] = _player_history(cursor, server, player_id, aliases, game_edition, percentiles)
    finally:
        db.close()
    return jsonify({'available': 1, 'text': "请求成功", 'result': result})


@app.route('/getSinglePlayer', methods=['GET'])
def getSinglePlayer():
    server = request.args.get('server')
    player_id = request.args.get('id')
    map_name = request.args.get('map')
    game_edition = _requested_edition(map_name)
    db = pymysql.connect(host=ip, user=app.dbname, password=app.dbpwd, database="jx3bla", port=3306, charset='utf8')
    cursor = db.cursor()
    try:
        result = _player_history(cursor, server, player_id, _map_aliases(map_name), game_edition, _published_percentiles())
    finally:
        db.close()
    return jsonify({'available': 1, 'text': "请求成功", 'result': result})


@app.route('/getMaps', methods=['GET'])
def getMapsfunc():
    result = {}
    for map in MAP_DICT:
        result[map] = getAllMapInfoFromID(map)
    return jsonify({'available': 1, 'text': "请求成功", 'result': result})

@app.route('/getBossesFromMap', methods=['GET'])
def getBossesFromMapfunc():
    map = request.args.get('map')
    result = getBossesForMap(map)
    if not result:
        return jsonify({'available': 0, 'text': "地图不存在"})
    return jsonify({'available': 1, 'text': "请求成功", 'result': result})

@app.route('/getGameEditionFromMap', methods=['GET'])
def getGameEditionFromMapfunc():
    result = {}
    ranges = {}
    map = request.args.get('map')
    mapid = getIDFromMap(map)
    if mapid == "未知":
        return jsonify({'available': 0, 'text': "地图不存在"})
    for item in GAMEEDITION_RAW:
        if mapid in GAMEEDITION_RAW[item][1]:
            result[item] = GAMEEDITION_RAW[item][0]
            ranges[item] = GAMEEDITION_RAW[item][2]
    return jsonify({'available': 1, 'text': "请求成功", 'result': result,
                    'current': getGameEditionFromTime(mapid, time.time()),
                    'ranges': ranges, 'timezone': 'UTC+08:00'})

@app.route('/getHoFRank', methods=['GET'])
def getHoFfunc():
    map = request.args.get('map')
    boss = request.args.get("boss")
    orderby = request.args.get("orderby")
    if orderby not in ["firstkill", "speedrun"]:
        return jsonify({'available': 0, 'text': "排序方式不合法"})
    mapid = getIDFromMap(map)
    if mapid == "未知":
        return jsonify({'available': 0, 'text': "地图不存在"})

    db = pymysql.connect(host=ip, user=app.dbname, password=app.dbpwd, database="jx3bla", port=3306, charset='utf8')
    cursor = db.cursor()


    sql = 'SELECT hash, server, team, battletime, length FROM ActorStat WHERE team <> "" AND mapdetail=%s AND boss=%s'
    params = [mapid, boss]
    edition = _requested_edition(mapid)
    if edition != "all":
        sql += " AND gameEdition=%s"
        params.append(edition)
    try:
        cursor.execute(sql, params)
        result = cursor.fetchall()
    finally:
        db.close()
    resJson = {"table": []}

    resultDict = {}
    for item in result:
        endtime = item[3] + item[4] / 1000
        if orderby == "firstkill":
            value = endtime
        else:
            value = item[4]
        if item[2] not in resultDict:
            resultDict[item[2]] = [item[0], item[1], endtime, item[4], value]
        else:
            if value < resultDict[item[2]][4]:
                resultDict[item[2]] = [item[0], item[1], endtime, item[4], value]

    resultList = []
    for key in resultDict:
        resultList.append({"team": key, "hash": resultDict[key][0], "server": resultDict[key][1],
                           "endtime": resultDict[key][2], "length": resultDict[key][3], "key": resultDict[key][4]})

    resultList.sort(key = lambda x:x["key"])
    if len(resultList) > 100:
        resultList = resultList[0:100]

    for item in resultList:
        players = []
        acrossServer = 0
        with open("database/ActorStat/%s" % item["hash"], "r", encoding="utf-8") as f:
            jResult = parse_statistics(f.read())
            act = {"available": 0}
            if "act" in jResult:
                act["available"] = 1
            act = jResult["act"]
            for player in act["rdps"]["player"]:
                if act["rdps"]["player"][player]["name"][0] != "*":
                    players.append([act["rdps"]["player"][player]["name"], act["rdps"]["player"][player]["occ"]])
                if "·" in act["rdps"]["player"][player]["name"]:
                    acrossServer = 1
        if acrossServer:
            item["server"] = "跨服"
        item["player"] = players

    resJson["table"] = resultList

    return jsonify({'available': 1, 'text': "请求成功", 'result': resJson})


@app.route('/getXinfaRank', methods=['GET'])
def getXinfaRankfunc():
    map = request.args.get('map')
    boss = request.args.get("boss")
    orderby = request.args.get("orderby")
    if orderby not in ["score", "rhps", "thps", "hps", "rdps", "ndps", "mrdps", "mndps"]:
        return jsonify({'available': 0, 'text': "排序方式不合法"})
    mapid = _map_id(map)
    gameEdition = _requested_edition(mapid, default=None)
    if gameEdition is None:
        return jsonify({'available': 0, 'text': "未指定数据版本", 'result': []})
    percentiles = _published_percentiles()
    case = "general"
    if orderby in ["rhps", "hps"]:
        case = "healer"
    if orderby == "thps":
        case = axis_group(mapid, boss, _timing_board())
    if orderby == "rhps":
        case = window_group(revision=_window_board(mapid, boss, percentiles))
    elif orderby == "hps":
        case = panel_group("healer", _panel_board(mapid, boss, gameEdition, percentiles))

    occ_collect = []
    for key in OCC_PINYIN_DICT:
        occ_pinyin = OCC_PINYIN_DICT[key]
        if occ_pinyin == "unknown":
            continue
        if mapid == "未知":
            continue
        tablekey = "%s-%s-%s-%s-%s-%s" % (occ_pinyin, mapid, boss, case, orderby, gameEdition)
        entry = percentiles.get(tablekey)
        if entry is not None:
            table = json.loads(entry["value"])
            occ_collect.append({"name": occ_pinyin, "num": entry["num"], "value": table})

    occ_collect.sort(key=lambda x:-x["value"][75])

    # real_result = []
    # for line in occ_collect:
    #     real_result.append({"name": line[0], "value": result[line[0]]["value"], "num": result[line[0]]["num"]})

    return jsonify({'available': 1, 'text': "请求成功", 'result': occ_collect})


def _timing_board():
    revision = request.args.get("thpsRevision", type=int)
    return revision if revision is not None and 7 <= revision <= THPS_MODEL_REVISION else THPS_MODEL_REVISION


def _window_board(map_id, boss, percentiles):
    revision = request.args.get("rhpsRevision", type=int)
    if revision is not None and 1 <= revision <= RHPS_MODEL_REVISION:
        return revision
    current = axis_group(map_id, boss) or any(
        f"-{map_id}-{boss}-{window_group()}-rhps-" in key for key in percentiles)
    return RHPS_MODEL_REVISION if current else 1


def _panel_board(map_id, boss, edition, percentiles):
    revision = request.args.get("hpsRevision", type=int)
    if revision in (1, PANEL_HPS_REVISION):
        return revision
    group = panel_group("healer", PANEL_HPS_REVISION)
    prefix = f"-{map_id}-{boss}-{group}-hps-"
    if axis_group(map_id, boss) or any(prefix in key and (edition == "all" or key.endswith(f"-{edition}")) for key in percentiles):
        return PANEL_HPS_REVISION
    return 1


@app.route('/getRank', methods=['GET'])
def getRankfunc():
    map = request.args.get('map')
    boss = request.args.get("boss")
    occ = request.args.get("occ")
    page = max(1, request.args.get("page", 1, type=int))
    orderby = request.args.get("orderby")
    alltime = request.args.get("alltime", "1").lower() not in ("0", "false")
    gameEdition = _requested_edition(map)
    if orderby is None:
        orderby = "score"
    if orderby not in ["score", "rhps", "thps", "hps", "rdps", "ndps", "mrdps", "mndps", "battletime"]:
        return jsonify({'available': 0, 'text': "排序方式不合法"})
    if orderby == "thps":
        order_id = None
    elif orderby == "battletime":
        order_id = 14
    else:
        if alltime:
            order_id = STAT_ID[orderby]
        else:
            order_id = RANK_ID[orderby]

    db = pymysql.connect(host=ip, user=app.dbname, password=app.dbpwd, database="jx3bla", port=3306, charset='utf8')
    cursor = db.cursor()

    numPerPage = 50

    map_id = _map_id(map)
    sql = "SELECT * FROM ReplayProStat WHERE mapdetail IN %s AND boss=%s AND occ=%s AND public=1"
    args = [_map_aliases(map), boss, occ]
    if gameEdition != "all":
        sql += " AND gameEdition=%s"
        args.append(gameEdition)
    try:
        cursor.execute(sql, args)
        result = cursor.fetchall()
    finally:
        db.close()
    percentiles = _published_percentiles()
    resJson = {"table": []}

    result = list(result)
    result_var = []
    qualities = {}
    healing_metrics = {}
    window_board = orderby == "rhps" and _window_board(map_id, boss, percentiles)
    panel_board = orderby == "hps" and _panel_board(map_id, boss, gameEdition, percentiles)
    for line in result:
        if str(line[31]) in MIN_RANK_CLIENT_BY_GAME_EDITION and not isReplayRankEligible(line):
            continue
        line_var = list(line)
        if orderby in ("thps", "rhps", "hps"):
            metrics = _web_metrics(line)
            timing, window, panel = metrics[:3]
            if ((panel_board and (panel or 1) != panel_board) or
                    (window_board and ((window or 1) != window_board or metrics[5] is False)) or
                    (orderby == "thps" and (timing is None or metrics[6] != _timing_board()))):
                continue
            healing_metrics[line[8]] = metrics
        if parseEdition(line[10]) < parseEdition("8.1.0") and occ in ["lingsu", "butianjue", "yunchangxinjing"]:
            line_var[3] -= 10000
        if orderby == "thps":
            order_value = timing if alltime else _timing_rank(line, timing, percentiles, metrics[6])
        else:
            order_value = line_var[order_id]
        if not _finite_metric(order_value) or (not alltime and orderby != "battletime" and not is_valid_rank(order_value)):
            continue
        line_var.append(order_value)
        skip = 0
        if parseEdition(line[10]) < parseEdition("8.4.0") and getIDFromMap(line[5]) == "588" and line[6] == "李重茂":
            skip = 1
        if parseEdition(line[10]) < parseEdition("8.5.0") and getIDFromMap(line[5]) == "588" and line[6] == "李重茂" and line[0] in ["傲血戰意", "共結來緣"]:
            skip = 1
        if parseEdition(line[10]) < parseEdition("8.5.0") and orderby in ["rdps", "mrdps", "ndps", "mndps"] and line_var[STAT_ID[orderby]] == 0 and \
                occ in ["taixuanjing", "wenshuijue", "xiaochenjue", "beiaojue", "linghaijue", "yinlongjue", "gufengjue"]:
            skip = 1
        if not skip:
            if orderby in ("score", "rdps", "mrdps"):
                quality = _replay_rank_quality(line)
                qualities[line[8]] = quality
                if not quality["rankEligible"][orderby]:
                    continue
            result_var.append(line_var)
    result_var.sort(key=lambda x:-x[-1])

    result_nodup = []
    id_dict = {}
    for line in result_var:
        uid = "%s-%s-%s" % (line[0], line[1], line[31])
        if uid not in id_dict:
            id_dict[uid] = 1
            result_nodup.append(line)

    for i in range((page-1)*numPerPage, page*numPerPage):
        if i < len(result_nodup):
            record = result_nodup[i]
            if parseEdition(record[10]) < parseEdition("8.1.0") and occ in ["lingsu", "butianjue", "yunchangxinjing"]:
                record[3] += 10000
            resJson["table"].append(_replay_row(record, qualities.get(record[8]), percentiles, healing_metrics.get(record[8])))

    resJson["num"] = len(result_nodup)
    return jsonify({'available': 1, 'text': "请求成功", 'result': resJson})
    
# @app.route('/uploadXiangZhiData', methods=['POST'])
# def uploadXiangZhiData():
#     jdata = json.loads(request.form.get('jdata'))
#     print(jdata)
#     server = jdata["server"]
#     id = jdata["id"]
#     score = jdata["score"]
#     battleDate = jdata["battledate"]
#     mapDetail = jdata["mapdetail"]
#     edition = jdata["edition"]
#     hash = jdata["hash"]
#     statistics = jdata["statistics"]
#
#     if "public" not in jdata:
#         jdata["public"] = 0
#
#     public = jdata["public"]
#
#     if "time" not in jdata:
#         jdata["time"] = 0
#     if "begintime" not in jdata:
#         jdata["begintime"] = 0
#     if "userid" not in jdata:
#         jdata["userid"] = "unknown"
#
#     submitTime = jdata["time"]
#     battleTime = jdata["begintime"]
#     userID = jdata["userid"]
#     editionFull = parseEdition(edition)
#
#     #增加五个字段：editionfull INT, userid VARCHAR(32), battletime INT, submittime INT, instanceid VARCHAR(32)
#
#     db = pymysql.connect(host=ip, user=app.dbname, password=app.dbpwd, database="jx3bla", port=3306, charset='utf8')
#     cursor = db.cursor()
#
#     sql = '''SELECT score from XiangZhiStat WHERE mapdetail = "%s"'''%mapDetail
#     cursor.execute(sql)
#     result = cursor.fetchall()
#
#     num = 0
#     numOver = 0
#     for line in result:
#         if line[0] == 0:
#             continue
#         num += 1
#         if score > line[0]:
#             numOver += 1
#
#     print(num, numOver)
#
#     sql = '''SELECT * from XiangZhiStat WHERE hash = "%s"'''%hash
#     cursor.execute(sql)
#     result = cursor.fetchall()
#
#     if result:
#         if parseEdition(result[0][5]) >= parseEdition(edition):
#             print("Find Duplicated")
#             db.close()
#             return jsonify({'result': 'dupid', 'num': num, 'numOver': numOver})
#         else:
#             print("Update edition")
#
#     sql = '''DELETE FROM XiangZhiStat WHERE hash = "%s"'''%hash
#     cursor.execute(sql)
#
#     sql = """INSERT INTO XiangZhiStat VALUES ("%s", "%s", %d, "%s", "%s", "%s", "%s", "%s", %d, %d, "%s", %d, %d, "")"""%(
#         server, id, score, battleDate, mapDetail, edition, hash, statistics, public, editionFull, userID, battleTime, submitTime)
#     cursor.execute(sql)
#     db.commit()
#     db.close()
#
#     return jsonify({'result': 'success', 'num': num, 'numOver': numOver})
    
def initializePercent():
    _percentile_snapshot(force=True)


if __name__ == '__main__':
    import signal
    
    config = configparser.RawConfigParser()
    config.read_file(open('./settings.cfg'))
    
    app.dbname = config.get('jx3bla', 'username')
    app.dbpwd = config.get('jx3bla', 'password')
    app.debug = config.getboolean('jx3bla', 'debug')
    
    initializePercent()
    
    app.run(host='0.0.0.0',port=8009,debug=app.debug,threaded=True)

