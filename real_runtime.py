"""Launch copied application code only in an explicitly isolated laptop workspace."""
import ipaddress
import os
from pathlib import Path
import socket
import sys

kind, source, port = sys.argv[1:]
source = Path(source).resolve()
port = int(port)
if os.environ.get('DEPLOY_ENV') != 'test' or '.local' not in source.parts:
    raise SystemExit('Only the local test workspace is supported')

# Block Python application connections to LAN/Internet, including DNS names.
original_connect = socket.socket.connect
def isolated_connect(sock, address):
    if isinstance(address, tuple):
        host = address[0]
        try:
            allowed = host == 'localhost' or ipaddress.ip_address(host).is_loopback
        except ValueError:
            allowed = False
        if not allowed:
            raise OSError('External networking is disabled in this test')
    return original_connect(sock, address)
socket.socket.connect = isolated_connect

if kind == 'novotent':
    if any(os.environ.get(prefix + '_HOST') != '127.0.0.1' or
           os.environ.get(prefix + '_NAME') not in ('novotent_test','verify_backup') or
           os.environ.get(prefix + '_PORT') != os.environ.get('DEPLOY_TEST_DB_PORT','55438') for prefix in ('DB_PRIMARY','DB_BACKUP')) or os.environ.get('DEPLOY_TEST_DB_PORT','55438') not in ('55438','65438'):
        raise SystemExit('Expected disposable PostgreSQL only')
    sys.path.insert(0, str(source / 'backend'))
    if os.environ['DB_PRIMARY_NAME']=='novotent_test':
        sys.path.insert(0, str(source / 'backend/tests/integration'))
        import test_api_postgres as fixtures
        fixtures.ApiPostgresTests.setUpClass()
        application=fixtures.ApiPostgresTests.app
    else:
        import app
        application=app.app
    application.run(host='127.0.0.1', port=port, threaded=True, use_reloader=False)
elif kind == 'transcriber':
    sys.path.insert(0, str(source / 'screen/server'))
    import app
    app.initialize()
    # Real receiver routes and SQLite; no background workers or real sources.
    app.BoundedThreadingHTTPServer(('127.0.0.1',port),app.Handler).serve_forever()
elif kind == 'voice':
    sys.path.insert(0,str(source/'voice'))
    from orchestrator.transcribe import app
    import uvicorn
    # No ingest/relabel startup workers, no working SMB shares or models.
    uvicorn.run(app,host='127.0.0.1',port=port,lifespan='off',log_level='warning')
else:
    raise SystemExit('Unknown application')
