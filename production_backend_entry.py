"""Serve real production data, rejecting writes until rollout health checks pass."""
import os
from pathlib import Path
import sys

root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root/'backend'))
import app
from flask import request,jsonify

@app.app.before_request
def rollout_gate():
    if (root/'deploy-cicd/ready').is_file():return None
    reads={('/auth/login','POST'),('/api/department-versions','POST'),('/status-matrix','POST'),
           ('/status-matrix','GET'),('/api/hangar-chat/rooms','GET')}
    if (request.path,request.method) not in reads and request.method!='OPTIONS':
        return jsonify(error='Обновление приложения. Повторите действие через минуту.'),503

if __name__=='__main__':
    app.app.run(host=os.getenv('FLASK_HOST','0.0.0.0'),port=int(os.getenv('FLASK_PORT','987')),threaded=True,use_reloader=False)
