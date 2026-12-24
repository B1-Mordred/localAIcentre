"""Run in the offline worker image with --pids-limit 32, no production data."""
import http.client
import importlib.util
import json
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

def main():
    spec = importlib.util.spec_from_file_location('supervisor', '/usr/local/libexec/b1-facefusion-supervisor.py')
    sup = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sup)

    cg = Path('/sys/fs/cgroup')
    assert (cg / 'pids.max').read_text().strip() == '32', 'only run inside a disposable 32-task container'
    stop = threading.Event()
    ready = threading.Event()
    results = []
    worker = sup.FaceFusionProcessSupervisor()
    worker.session = 'test'
    worker.process = Mock(pid=999999)
    worker.process.poll.return_value = None
    worker.desired_state = 'running'
    worker.lease_deadline_epoch = time.time() + 10
    sup.Handler.supervisor = worker


    def client():
        ready.wait(8)
        deadline = datetime.fromtimestamp(time.time() + 100, timezone.utc).isoformat()
        for path in ('/healthz', '/auth', '/b1/runtime/renew', '/b1/media/list', '/b1/runtime/status'):
            conn = http.client.HTTPConnection(*server.server_address, timeout=4)
            body = json.dumps({'job_id': 'test', 'lease_expires_at': deadline}) if path.endswith('renew') else None
            headers = {} if path.endswith('status') else {'Authorization': 'Bearer offline-only'}
            conn.request('POST' if body else 'GET', path, body, headers)
            resp = conn.getresponse()
            resp.read()
            results.append(resp.status)
            conn.close()


    with sup.ControlServer(('127.0.0.1', 0), sup.Handler) as server, patch.object(sup, 'read_token', return_value='offline-only'):
        server.timeout = 3
        client_thread = threading.Thread(target=client)
        client_thread.start()
        try:
            # Saturate ONLY this test container, without forcing a failed fork.
            while int((cg / 'pids.current').read_text()) < 32:
                threading.Thread(target=stop.wait, args=(25,), daemon=True).start()
            ready.set()
            for _ in range(5):
                server.handle_request()
            client_thread.join(timeout=3)
            assert results == [200, 204, 200, 503, 401], results
            assert worker.lease_deadline_epoch > time.time() + 50
            print('At 32/32 tasks, health/auth/renew/media/unauthorized:', results)
        finally:
            stop.set()
            with worker.lock:
                worker.process = None
            worker.close()


if __name__ == '__main__':
    main()
