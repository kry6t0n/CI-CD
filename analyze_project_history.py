"""Aggregate filenames and frequencies only. Never read env/data or commit bodies."""
import argparse
from collections import Counter
import json
from pathlib import Path

from release_plan import git, nonruntime, untracked_source_count


def analyze(repo,limit):
    try:ref=git(repo,'symbolic-ref','--quiet','refs/remotes/origin/HEAD').decode().strip()
    except Exception:ref='HEAD'
    text=git(repo,'log','--no-merges','-n',str(limit),'--format=@@%H %cs','--name-only',ref).decode('utf-8')
    dates=[];counter=Counter();commits=0
    for line in text.splitlines():
        if line.startswith('@@'):
            commits+=1;dates.append(line.split()[-1]);continue
        path=line.strip()
        if not path:continue
        counter[path]+=1
    def runtime(path):
        return not (nonruntime(path) or path.lower().endswith(('.md','.txt','.png','.jpg','.pdf','.docx')) or
            path.startswith(('outputs/','artifacts/','docs/','changes/','backups/','.github/')))
    dirty=[p for p in git(repo,'diff','--name-only','-z','HEAD').decode('utf-8').split('\0') if p]
    divergence=git(repo,'rev-list','--left-right','--count',ref+'...HEAD').decode().split()
    return {'ref':ref,'commits':commits,'newest_date':dates[0] if dates else None,
            'oldest_date':dates[-1] if dates else None,
            'top_runtime_paths':[(p,n) for p,n in counter.most_common() if runtime(p)][:18],
            'top_directories':Counter(
                {prefix:sum(n for p,n in counter.items() if p.startswith(prefix)) for prefix in
                 ('src/','backend/','screen/server/','screen/server/static/','screen/vision/','voice/orchestrator/','voice/diarizer/','portal/','scripts/','gpu/')}).most_common(),
            'dirty_tracked_paths':dirty,'has_uncommitted_changes':bool(dirty),
            'untracked_source_files':untracked_source_count(repo),
            'local_behind_ref':int(divergence[0]),'local_ahead_ref':int(divergence[1])}


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--sources',type=Path,required=True);parser.add_argument('--limit',type=int,default=100)
    parser.add_argument('--output',type=Path,default=Path(__file__).resolve().parent/'.local/history-analysis.json');args=parser.parse_args()
    if not 1<=args.limit<=1000:parser.error('limit must be between 1 and 1000')
    if not args.output.resolve().is_relative_to(Path(__file__).resolve().parent/'.local'):
        parser.error('Raw history reports must stay in the ignored .local directory')
    result={name:analyze(args.sources/folder,args.limit) for name,folder in (
        ('novotent','novotentxslx'),('designer','easy_designer_easy'),('transcriber','transcribator-audio-pc_screen'))}
    args.output.parent.mkdir(exist_ok=True,parents=True)
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    for name,value in result.items():
        print(name,value['ref'],value['commits'],value['oldest_date'],value['newest_date'])
        for path,count in value['top_runtime_paths'][:8]:print(' ',count,path)
        print(' dirty tracked paths:',len(value['dirty_tracked_paths']))


if __name__=='__main__':main()
