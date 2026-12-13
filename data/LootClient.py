"""Desktop transport. The preview bytes are the request body; credentials travel separately."""
import hashlib
import json
import os
import secrets
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import build_opener, HTTPRedirectHandler

from ConfigTools import Config, _identity_lock
from ServerAddress import FALLBACK_ADDRESS
from data.LootCatalog import BOSSES, LOOT_REVISION, MAPS, SEASON_START, battle_id, sources, validated_previous
from data.UploadTransport import upload_request


def origin():
    address=os.environ.get('JX3BLA_LOOT_ORIGIN') or 'https://'+FALLBACK_ADDRESS['logs']['host']
    url=urlsplit(address)
    if (url.scheme!='https' and not (url.scheme=='http' and url.hostname in ('localhost','127.0.0.1','::1'))) or not url.hostname or url.username or url.password or url.path.strip('/') or url.fragment or url.query:
        raise ValueError('掉率服务地址无效')
    return address.rstrip('/')


def identity(config):
    """Do not invoke legacy account registration (which sends a MAC address)."""
    with _identity_lock:
        disk=Config(config.filename,offline=True)
        saved=disk.item['user'].get('lootidentity')
        if saved:return saved
        uuid=disk.userUuid
        key=hashlib.sha256(('jx3bla/loot/v1/'+uuid).encode()).hexdigest() if uuid else secrets.token_hex(32)
        config.saveSettings({'user':{'lootidentity':key}})
        return key


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args):
        return None


def post(path,data,key):
    req = upload_request(origin() + '/loot/' + path, data,
                         headers={'Content-Type': 'application/json', 'Authorization': 'Bearer ' + key})
    try:
        with build_opener(_NoRedirect()).open(req,timeout=30) as response:
            return json.load(response)
    except HTTPError as exc:
        try:msg=json.loads(exc.read(4096))['error']
        except (ValueError,KeyError):msg=f'掉率服务返回 HTTP {exc.code}'
        raise ValueError(msg) from exc


def prepare(battles):
    """Build the wire format from an explicit allowlist, independently of local diagnostics."""
    public = []
    for row in battles:
        mid, boss, opened = (row[k] for k in ('map', 'boss', 'opened'))
        if (any(type(value) is not int for value in (mid, boss, opened))
                or mid not in MAPS or not 1 <= boss <= len(BOSSES) or opened < SEASON_START):
            raise ValueError('掉落记录的副本或时间无效')
        entry = {'map': mid, 'boss': boss, 'opened': opened}
        for field in ('items', 'bonus', 'inferred'):
            items = row[field]
            if not isinstance(items, dict) or any(
                boss not in sources(name, mid) or type(quantity) is not int or not 1 <= quantity <= 20
                for name, quantity in items.items()
            ):
                raise ValueError('掉落清单含有图鉴范围以外的物品或数量')
            entry[field] = dict(items)
        entry['battle'] = battle_id(mid, boss, opened, entry['items'])
        if 'previous' in row:
            entry['previous'] = validated_previous(mid, boss, opened, entry['items'], row['previous'])
        public.append(entry)
    return [json.dumps({'revision':LOOT_REVISION, 'battles':public[i:i+256]},ensure_ascii=False,indent=2).encode('utf8')
            for i in range(0,len(public),256)]


def upload(config,batches,step):
    key=identity(config);new=credits=expires=0
    for i,body in enumerate(batches,1):
        step(f'正在上传第 {i} / {len(batches)} 批')
        ack=post('upload',body,key)
        count=len(json.loads(body)['battles'])
        if ack.get('accepted')!=count:raise ValueError('服务端未确认整批数据，可重新上传。')
        new+=ack['newBattles'];credits+=ack['newContributions'];expires=ack['expires']
    return new,credits,expires


def statistics_url(config):
    ticket=post('ticket',b'{}',identity(config))['ticket']
    if len(ticket)!=64 or any(c not in '0123456789abcdef' for c in ticket):raise ValueError('无法取得浏览凭据')
    return origin()+'/loot/#'+ticket
