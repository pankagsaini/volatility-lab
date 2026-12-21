"""Read-only transport for a bounded, isolated retention observation."""
import json
import os
import re
import tomllib
from pathlib import Path
from urllib.request import HTTPRedirectHandler, Request, build_opener

API = 'https://api.cloudflare.com/client/v4'
ROOT = Path(__file__).resolve().parents[1]


class RejectRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError("Unexpected API redirect")


def request(url, token, payload=None):
    raw = None if payload is None else json.dumps(payload).encode()
    req = Request(url, data=raw, headers={'Authorization': 'Bearer ' + token,
                                         'Content-Type': 'application/json', 'Accept': 'application/json'})
    with build_opener(RejectRedirect).open(req, timeout=25) as response:
        data = response.read(8_000_001)
        if response.status != 200 or len(data) > 8_000_000:
            raise ValueError("Invalid API response")
        return json.loads(data)


def count(value):
    if type(value) is not int or value < 0:
        raise ValueError("Invalid measurement")
    return value


class Reader:
    def __init__(self):
        self.account = os.environ['VL_D1_ACCOUNT_ID'].strip()
        self.token = os.environ['VL_D1_READ_TOKEN'].strip()
        if not re.fullmatch('[a-f0-9]{32}', self.account) or not self.token:
            raise ValueError("Missing existing read-only configuration")
        self.url = f'{API}/accounts/{self.account}/d1/database'
        self.calls = self.reads = self.writes = self.analytics = 0
        doc = request(self.url + '?per_page=100', self.token)
        cfg = tomllib.loads((ROOT/'operations/iv-backup/wrangler.toml').read_text())
        dbs = {d['name']: d for d in doc['result']}
        if doc['success'] is not True or len(dbs) != 10 or len(doc['result']) != 10:
            raise ValueError("Unexpected database inventory")
        self.dbs = {item['binding']: dbs[item['database_name']] for item in cfg['d1_databases']}
        if len({d['uuid'] for d in self.dbs.values()}) != 10:
            raise ValueError("Unexpected binding map")
        sizes = [count(d['file_size']) for d in self.dbs.values()]
        if min(sizes) <= 0:
            raise ValueError("Empty database")
        self.storage = {'allocatedBytes': sum(sizes), 'largestBytes': max(sizes),
                        'buffers': {s: self.dbs['EOD_'+s]['file_size'] for s in ('NIFTY', 'SENSEX', 'BANKNIFTY', 'FINNIFTY', 'MIDCPNIFTY')}}

    def read(self, binding, sql, params=()):
        if (binding not in self.dbs or
                not sql.strip().upper().startswith('SELECT ') or ';' in sql or
                self.calls >= 80 or self.reads >= 50_000):
            raise ValueError("Read outside the observation budget")
        db = self.dbs[binding]['uuid']
        if not re.fullmatch('[0-9a-f-]{36}', db):
            raise ValueError("Unexpected database reference")
        self.calls += 1
        doc = request(self.url+'/'+db+'/query', self.token, {'sql': sql, 'params': list(params)})
        result, = doc['result']
        meta = result['meta']
        self.writes += count(meta['rows_written'])
        if (doc['success'] is not True or result['success'] is not True or
                self.writes or meta.get('changed_db') or not isinstance(result['results'], list)):
            raise ValueError("Read verification failed")
        self.reads += count(meta['rows_read'])
        if self.reads > 50_000:
            raise ValueError("Unexpected row count")
        return result['results']

    def query(self, gql, variables):
        if self.analytics >= 2 or not gql.strip().startswith('query'):
            raise ValueError("Unexpected analytics request")
        self.analytics += 1
        return request(API+'/graphql', self.token, {'query': gql, 'variables': {**variables, 'acct': self.account}})
