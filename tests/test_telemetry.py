import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import diagnostics as d, telemetry as t
from app.collector import publishers
from app.restream_manager import app, CONFIG_STORE


class TelemetryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'history.sqlite3'
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        d.initialize(self.db)
        self.ip = '192.0.2.1'

    def point(self, now, rate, rtt, count, port=12345):
        d.observe(self.db, now, {5:(now-90,now*100,rate)}, {})
        with self.db:
            t.sample(self.db, now, {5:(self.ip,None)}, [
                dict(ip=self.ip,port=port,rtt=rtt,rcv_ooopack=count,data_segs_in=100+count)])

    def test_existing_history_is_readable(self):
        self.db.execute('INSERT INTO flags VALUES(90,5001,"in","FIN")')
        d.observe(self.db, 91, {5:(30,5,1000)}, {})
        d.initialize(self.db)
        self.point(100,3000,21,11)
        r = d.report(self.path, 101, 1, 5)
        self.assertIsNone(r['flags'][0]['ip'])
        self.assertEqual(len(r['sessions']),2)

    def test_aggregate_and_match_first_close(self):
        self.point(100,2000,22,10)
        self.point(105,4000,18,14)
        d.observe(self.db, 106, {}, {}, [
            (105.1,12345,'out','RST','192.0.2.2'),
            (105.3,12345,'in','FIN',self.ip),
            (105.4,12345,'out','FIN',self.ip)])
        with self.db:
            t.link_closures(self.db,107)
        r = d.report(self.path,108,1,5)
        s = r['sessions'][0]
        self.assertEqual((s['rate_avg'],s['rate_max']),(3000,4000))
        self.assertEqual((s['rtt_avg'],s['rtt_min'],s['rtt_max']),(20,18,22))
        self.assertEqual((s['close_flag'],s['close_direction']),('FIN','in'))
        self.assertEqual((s['data_segs_in'],s['rcv_ooopack']),(114,14))
        self.assertEqual(r['chart']['points'][-1][-1],4)
        self.assertEqual(r['sockets'][0]['place'],5)
        self.assertEqual(r['flags'][0]['ip'],self.ip)
        d.observe(self.db,117,{5:(1,100,10)}, {})
        self.assertEqual(d.report(self.path,118,1,5)['chart']['markers'],[116])
        self.assertEqual(d.report(self.path,118,1,6)['chart']['markers'],[])

    def test_ambiguous_proxy_is_not_assigned(self):
        sockets = [dict(ip=self.ip,port=k) for k in (22,33)]
        peers = {1:(self.ip,None),5:(self.ip,None)}
        self.assertEqual(t.bind_sockets(self.db,{1:1,5:2},peers,sockets),{})
        peers[5] = self.ip,33
        self.assertEqual(t.bind_sockets(self.db,{1:1,5:2},peers,sockets),{5:sockets[1]})

    def test_no_negative_delta_or_gap_bridging(self):
        self.point(100,2000,22,10)
        self.point(105,2000,22,8)
        self.point(130,2000,22,20)
        self.assertTrue(all(x[-1] is None for x in d.report(self.path,130,1,5)['chart']['points']))

    def test_private_xml_address_and_name_only(self):
        peers = {}
        publishers('<rtmp><application><name>place5</name><live><stream><client><publishing/>'
                   '<address>192.0.2.1</address></client></stream></live></application></rtmp>', peers)
        self.assertEqual(peers[5],(self.ip,None))
        self.point(100,3000,21,10)
        with patch.object(d,'DATABASE',self.path), patch.object(CONFIG_STORE,'load',return_value={
                'fields':{'5':{'name':'Court','stream_key':'secret','key':'password'}}}):
            response = app.test_client().get('/api/node/diagnostics')
        self.assertEqual(response.json['names'],{'5':'Court'})
        self.assertNotIn(b'secret',response.data)
        self.assertNotIn(b'password',response.data)
        self.assertEqual(response.headers['Cache-Control'],'no-store')

    def test_old_peer_data_expires(self):
        self.point(100,3000,21,10)
        d.observe(self.db,101,{}, {},[(101,12345,'in','RST',self.ip)])
        with self.db:
            t.link_closures(self.db,102)
            self.assertEqual(self.db.execute("SELECT close_flag FROM network").fetchone()[0],'RST')
            self.db.execute('DELETE FROM sessions')
            self.db.execute('DELETE FROM flags')
            for table in ['network','flag_peers']:
                self.assertEqual(self.db.execute('SELECT count(*) FROM '+table).fetchone()[0],0)

    def test_shared_proxy_unique_syn_or_ambiguous_starts(self):
        sockets = [dict(ip=self.ip,port=k) for k in (22,33)]
        peers = {1:(self.ip,None),5:(self.ip,None)}
        d.observe(self.db, 99, {1:(20,10,32),5:(.5,10,32)}, {},[(98.3,33,'in','SYN',self.ip)])
        self.assertEqual(t.bind_sockets(self.db,{1:1,5:2},peers,sockets),{5:sockets[1]})
        self.db.execute('UPDATE sessions SET started=98.7 WHERE id=1')
        self.assertEqual(t.bind_sockets(self.db,{1:1,5:2},peers,sockets),{})
