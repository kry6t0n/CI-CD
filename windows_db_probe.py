"""Read only database size/version; never prints connection details or business data."""
import argparse
from contextlib import closing
import json
from pathlib import Path


def probe(project):
    from dotenv import dotenv_values
    import psycopg2
    settings=dotenv_values(Path(project)/'.env_global',encoding='utf-8-sig')
    results=[]
    for prefix in ('DB_PRIMARY','DB_BACKUP'):
        item={'source':prefix}
        try:
            if settings.get(prefix+'_NAME') != 'novotent_xslx':
                raise ValueError('Expected production database identity')
            with closing(psycopg2.connect(host=settings[prefix+'_HOST'],port=int(settings.get(prefix+'_PORT') or 5432),
                 dbname=settings[prefix+'_NAME'],user=settings[prefix+'_USER'],password=settings[prefix+'_PASSWORD'],
                 connect_timeout=5,options='-c default_transaction_read_only=on -c statement_timeout=5000 -c lock_timeout=1000')) as connection:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT current_setting('server_version_num')::int, pg_database_size(current_database()), current_setting('transaction_read_only')")
                    version,size,readonly=cursor.fetchone()
                    if readonly != 'on':raise ValueError('Read-only mode required')
                    item.update(serverVersion=version,major=version//10000,sizeBytes=size,readOnly=True)
        except Exception as error:
            item['errorType']=type(error).__name__
        results.append(item)
    return {'databases':results}


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--project',required=True);parser.add_argument('--output',required=True)
    args=parser.parse_args()
    try:result=probe(args.project)
    except Exception as error:result={'errorType':type(error).__name__}
    Path(args.output).write_text(json.dumps(result,indent=2),encoding='utf-8')
    print('Read-only database metadata report saved; credentials and business data are omitted.')
