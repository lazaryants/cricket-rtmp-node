import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import diagnostics as d
from app.collector import publishers, parse_sockets
from app.monitoring import merge_rtmp_snapshot
from app.restream_manager import app


class DiagnosticTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'test.db'
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        d.initialize(self.db)

    def test_return_and_manual_stop(self):
        d.observe(self.db, 100, {1:(5, 20, 200), 5:(4, 30, 400)}, {})
        d.observe(self.db, 101, {}, {})
        d.observe(self.db, 112, {5:(.6, 10, 800)}, {})
        result = d.report(self.path, 112, 1, 0)
        self.assertEqual(result['summary']['returns'], 1)
        self.assertEqual(result['sessions'][0]['gap'], 10.4)
        self.assertEqual(d.report(self.path, 112, 1, 1)['summary']['returns'], 0)
        self.assertFalse(d.report(self.path, 130, 1, 0)['online'])

    def test_no_phantom_drop_during_xml_outage_or_collector_restart(self):
        d.observe(self.db, 100, {5:(3, 10, 8)}, {})
        d.observe(self.db, 104, None, {})
        d.initialize(self.db)
        d.observe(self.db, 109, {5:(12, 50, 9)}, {})
        self.assertEqual(d.report(self.path, 109, 1, 5)['summary']['total'], 1)
        d.observe(self.db, 120, {}, {})
        d.observe(self.db, 121, {5:(.1, 1, 5)}, {})
        rows = d.report(self.path, 121, 1, 5)['sessions']
        self.assertEqual(rows[1]['reason'], 'unknown')
        self.assertIsNone(rows[0]['gap'])

    def test_worker_change_while_hls_continues(self):
        d.observe(self.db, 20, {1:(10, 800, 22)}, {})
        d.observe(self.db, 21, {}, {1:20.9})
        d.observe(self.db, 22, {}, {1:21.8})
        result = d.report(self.path, 22, 1, 1)['sessions'][0]
        self.assertEqual(result['source'], 'hls')
        self.assertIsNone(result['bitrate'])
        self.assertIsNone(result['ended'])

    def test_replace_and_long_break(self):
        d.observe(self.db, 100, {1:(10, 100, 8)}, {})
        d.observe(self.db, 101, {1:(.5, 10, 8)}, {})
        d.observe(self.db, 102, {}, {})
        d.observe(self.db, 190, {1:(.5, 10, 8)}, {})
        result = d.report(self.path, 190, 1, 1)
        self.assertEqual(result['summary']['returns'], 1)
        self.assertIsNone(result['sessions'][0]['gap'])

    def test_no_keys_or_addresses(self):
        xml = '<rtmp><application><name>place5</name><live><stream><name>secret</name><time>500</time><bytes_in>800</bytes_in><client><publishing/><address>10.0.0.1</address></client></stream></live></application></rtmp>'
        self.assertEqual(publishers(xml), {5:(.5,800,0)})
        self.assertEqual(publishers(xml.replace('<publishing/>','')), {})
        self.assertEqual(publishers(xml.replace('place5','place17')), {})

    def test_flags_are_global_and_sanitized(self):
        peer = '10.0.0.1.46264'
        node = '10.0.0.2.1935'
        incoming = d.parse_flag(f'90.123 IP {peer} > {node}: Flags [F.], seq 20')
        outgoing = d.parse_flag(f'91.456 IP {node} > {peer}: Flags [R], seq 21')
        self.assertEqual(incoming, (90.123, 46264, 'in', 'FIN', '10.0.0.1'))
        self.assertEqual(outgoing, (91.456, 46264, 'out', 'RST', '10.0.0.1'))
        self.assertIsNone(d.parse_flag('unexpected log'))
        d.observe(self.db, 92, {}, {}, [incoming, outgoing])
        result = d.report(self.path, 92, 1, 5)
        self.assertEqual(len(result['flags']), 2)
        self.assertNotIn(peer, str(result))

    def test_api_unavailable_and_filters(self):
        with patch.object(d, 'DATABASE', self.path):
            client = app.test_client()
            url = '/api/node/diagnostics'
            self.assertEqual(client.get(url).status_code, 503)
            self.assertEqual(client.get(url+'?place=17').status_code, 400)
            self.assertEqual(client.get(url+'?hours=abc').status_code, 400)
            d.observe(self.db, 100, {}, {})
            self.assertEqual(client.get(url).status_code, 200)

    def test_cached_samples_hide_old_rate(self):
        cache = {}
        snapshot = {'applications':{'place1':{'stream_metrics':[{'input_bitrate_bps':500}]}}}
        merge_rtmp_snapshot(snapshot, {}, cache)
        app1 = merge_rtmp_snapshot({}, {}, cache)['applications']['place1']
        self.assertTrue(app1['cached'])
        self.assertIsNone(app1['stream_metrics'][0]['input_bitrate_bps'])

    def test_ss_extracts_only_peer_address(self):
        connections = parse_sockets("0 0 10.1.1.1:1935 10.1.1.2:46264  \n"
                                    "  cubic rtt:35.93/5 bytes_received:2048 data_segs_in:144134 rcv_ooopack:19816")
        self.assertEqual(connections, [dict(ip='10.1.1.2',port=46264, rtt=35.93, bytes_received=2048,
                                            data_segs_in=144134, rcv_ooopack=19816)])
