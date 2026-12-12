"""Read-only probe of webpack assets. No login, API request or database writes."""
import argparse
import json
import re
import urllib.request


def probe(base):
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(base.rstrip('/')+'/static/js/bundle.js',timeout=10) as response:
        body=response.read().decode('utf-8','replace')
    chunks=sorted(set(re.findall(r'[A-Za-z0-9_]*TZV5[A-Za-z0-9_]*',body)))
    details=[]
    for chunk in chunks:
        if not chunk.startswith('src_'):continue
        with opener.open(base.rstrip('/')+'/static/js/'+chunk+'.chunk.js',timeout=30) as response:
            text=response.read().decode('utf-8','replace')
        details.append({'chunk':chunk,'poisk_handler':'onApprovePoisk' in text,'sales_workflow':'persistSales' in text})
    return {'bytes':len(body),'main_has_poisk_handler':'onApprovePoisk' in body,'lazy_chunk_ids':chunks[:10],'modules':details}


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('base');args=parser.parse_args()
    print(json.dumps(probe(args.base)))
