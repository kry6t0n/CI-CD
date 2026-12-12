"""Connection diagnostics: endpoints and error categories, never passwords or rows."""
from contextlib import closing
import ipaddress
from pathlib import Path
import re
import socket


def safe_host(value):
    value=str(value or '')
    try:return str(ipaddress.ip_address(value))
    except ValueError:
        if re.fullmatch(r'[A-Za-z0-9_.-]{1,150}',value):return value
        raise ValueError('Invalid database host')


def tcp_probe(host,port):
    try:
        with socket.create_connection((host,port),timeout=3):return 'open'
    except ConnectionRefusedError:return 'refused'
    except TimeoutError:return 'timeout'
    except socket.gaierror:return 'dns-error'
    except OSError:return 'network-error'


def error_category(error):
    code=getattr(error,'pgcode',None)
    text=str(error).lower()
    if code=='28P01' or 'password authentication failed' in text:return 'password-authentication-failed'
    if code=='28000' or 'no pg_hba.conf entry' in text:return 'access-policy-rejected'
    if code=='3D000' or ('database' in text and 'does not exist' in text):return 'database-not-found'
    if code=='57P03':return 'database-not-ready'
    return 'database-connection-failed'


def diagnose(project,extra_endpoints=()):
    from dotenv import dotenv_values
    import psycopg2
    values=dotenv_values(Path(project)/'.env_global',encoding='utf-8-sig')
    report={'databaseAccessed':False,'databaseModified':False,'connections':[],'additionalEndpoints':[]}
    for prefix in ('DB_PRIMARY','DB_BACKUP'):
        row={'source':prefix}
        try:
            host=safe_host(values[prefix+'_HOST']);port=int(values.get(prefix+'_PORT') or 5432)
            if not 1<=port<=65535 or values.get(prefix+'_NAME')!='novotent_xslx':raise ValueError('Unexpected database configuration')
            if not all(values.get(prefix+'_'+key) for key in ('USER','PASSWORD')):raise ValueError('Incomplete credentials')
            row.update(host=host,port=port,tcp=tcp_probe(host,port))
            if row['tcp']=='open':
                report['databaseAccessed']=True
                try:
                    with closing(psycopg2.connect(host=host,port=port,dbname=values[prefix+'_NAME'],
                         user=values[prefix+'_USER'],password=values[prefix+'_PASSWORD'],connect_timeout=5,
                         options='-c default_transaction_read_only=on -c statement_timeout=5000 -c lock_timeout=1000')) as connection:
                        with connection.cursor() as cursor:
                            cursor.execute("SELECT current_setting('server_version_num')::int, current_setting('transaction_read_only')")
                            version,readonly=cursor.fetchone()
                            if readonly!='on':raise ValueError('Expected read-only connection')
                            row.update(database='connected',major=version//10000,readOnly=True)
                except Exception as error:row.update(database='failed',reason=error_category(error),errorType=type(error).__name__)
        except (ValueError,KeyError) as error:row.update(reason='configuration-invalid',errorType=type(error).__name__)
        report['connections'].append(row)
    for endpoint in extra_endpoints:
        host=safe_host(endpoint['host']);port=int(endpoint.get('port',5432))
        if not 1<=port<=65535:raise ValueError('Invalid diagnostic port')
        report['additionalEndpoints'].append({'host':host,'port':port,'tcp':tcp_probe(host,port)})
    return report
