"""Check only disposable workbook copies; never imports the application or opens SQL."""
import argparse
import ast
import gc
import json
from pathlib import Path
import shutil
import sys
import time

from owned_excel import existing_excel_pids,record,cleanup


def run(application,workspace):
    import xlwings as xw
    sys.dont_write_bytecode=True
    sys.path.insert(0,str(application/'backend'))
    from modules.department_inputs import constructor_inputs
    source={'description8':'Утепленный','description29':'Тент','description35':'Сэндвич-панель','description41':'Сэндвич-панель'}
    original={str(i):['Труба 60х40х3','СТ3'] for i in range(66,76)}
    normalized=constructor_inputs(original,source);results=[]
    for kind in ('b','d'):
        tree=ast.parse((application/f'backend/modules/norms_{kind}.py').read_text(encoding='utf-8-sig'))
        mapping=next(ast.literal_eval(n.value) for n in tree.body if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='ID_TO_CELL' for t in n.targets))
        target=workspace/('native-'+kind+'.xlsx');shutil.copyfile(application/f'backend/modules/ktov4{kind}.xlsx',target)
        before=existing_excel_pids();app=None;book=None;sheet=None;pid=None
        try:
            app=xw.App(visible=False,add_book=False);pid=app.pid
            if pid in before:raise ValueError('Existing Excel instance refused')
            record(workspace,pid);app.display_alerts=False
            book=app.books.open(str(target),update_links=False)
            sheet=next(s for s in book.sheets if s.name.strip()=='НОРМЫ ТИП '+kind.upper())
            post=sheet.range(mapping['76']).value
            for row in range(66,76):sheet.range(mapping[str(row)]).value=original[str(row)]
            for row in range(66,76):sheet.range(mapping[str(row)]).value=normalized[str(row)]
            app.calculate()
            for row in range(66,76):
                address=mapping[str(row)];number=int(address[1:])
                if sheet.range(address).value not in (None,'') or sheet.range('B'+str(number)).value not in (None,'') or sheet.range('C'+str(number)).value not in (None,'',0):raise ValueError('Inapplicable tension component remains in workbook')
            if sheet.range(mapping['76']).value!=post:raise ValueError('Frame post changed')
            book.save();results.append(kind.upper())
        finally:
            if book:book.close()
            book=None;sheet=None
            if app:app.quit()
            app=None;gc.collect();deadline=time.monotonic()+10
            while pid in existing_excel_pids() and time.monotonic()<deadline:time.sleep(.25)
            cleanup(workspace)
    extra=workspace/'templates.json'
    if extra.exists():
        for index,name in enumerate(json.loads(extra.read_text(encoding='utf-8'))):
            target=workspace/f'template-{index}.xlsx'
            shutil.copyfile(application/name,target)
            before=existing_excel_pids()
            app=None
            try:
                app=xw.App(visible=False,add_book=False)
                if app.pid in before:
                    app=None
                    raise ValueError('Existing Excel refused')
                record(workspace,app.pid)
                app.display_alerts=False
                app.api.AutomationSecurity=3
                book=app.books.open(str(target),update_links=False)
                app.calculate()
                book.save()
                book.close()
            finally:
                if app:app.quit()
                cleanup(workspace)
    return {'status':'native-constructor-check-passed','workbookTypes':results,'productionDatabaseAccessed':False}


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--application',type=Path,required=True);p.add_argument('--workspace',type=Path,required=True);a=p.parse_args()
    print(json.dumps(run(a.application.resolve(),a.workspace.resolve())))
