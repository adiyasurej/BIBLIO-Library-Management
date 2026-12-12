"""Flask adapter with a dependency-free local WSGI fallback."""
import argparse
import json
import logging
import mimetypes
import re
import sqlite3
import threading
import webbrowser
from pathlib import Path
from wsgiref.simple_server import make_server
from patterns import Database
from library import Library

ROOT=Path(__file__).resolve().parent
PAGES={'/','/books','/members','/loans','/reservations','/calendar','/notifications','/reports','/settings'}

def respond(status, body, content_type='application/json; charset=utf-8', extra=None):
    if not isinstance(body,bytes): body=json.dumps(body,ensure_ascii=False).encode('utf-8')
    return status, [('Content-Type',content_type),('Content-Length',str(len(body))),('Cache-Control','no-store'),('X-Content-Type-Options','nosniff'),('X-Frame-Options','DENY'),('Content-Security-Policy',"default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; img-src 'self' data:; object-src 'none'; frame-ancestors 'none'; base-uri 'none'"),*(extra or [])],body

def dispatch(lib,method,path,body=b'',content_type=''):
    try:
        if method=='GET':
            if path in PAGES: return respond(200,(ROOT/'templates/index.html').read_bytes(),'text/html; charset=utf-8')
            if path in ('/static/style.css','/static/app.js','/static/icon.svg'):
                p=ROOT/path.lstrip('/')
                return respond(200,p.read_bytes(),mimetypes.guess_type(p)[0]+'; charset=utf-8')
            if path=='/api/state': return respond(200,lib.state())
            if path.startswith('/api/export/'):
                kind=path.rsplit('/',1)[-1]
                return respond(200,lib.export(kind),'text/csv; charset=utf-8',[('Content-Disposition',f'attachment; filename="biblio-{kind}.csv"')])
            if path=='/api/backup':
                with lib.db.lock:
                    if not lib.db.backup_path.exists(): raise ValueError('Create a backup first.')
                    return respond(200,lib.db.backup_path.read_bytes(),'application/octet-stream',[('Content-Disposition','attachment; filename="library.backup.sqlite3"')])
        if method in ('POST','PUT','DELETE'):
            if not content_type.lower().startswith('application/json'): return respond(415,{'error':'JSON request required.'})
            data=json.loads(body or b'{}')
            if not isinstance(data,dict): raise ValueError('Invalid request.')
            result=None
            match=re.fullmatch(r'/api/(books|members)/(\d+)',path)
            if method=='POST' and path=='/api/books': result=lib.book(data)
            elif method=='POST' and path=='/api/members': result=lib.member(data)
            elif match and method in ('PUT','DELETE'):
                kind,id=match[1],int(match[2])
                if method=='PUT': result=(lib.book if kind=='books' else lib.member)(data,id)
                else: (lib.delete_book if kind=='books' else lib.delete_member)(id)
            elif method=='POST' and path=='/api/borrow': result=lib.borrow(data.get('book_id'),data.get('member_id'),data.get('due'))
            elif method=='POST' and path=='/api/return': result=lib.return_book(data.get('id'))
            elif method=='POST' and path=='/api/reserve': result=lib.reserve(data.get('book_id'),data.get('member_id'))
            elif method=='POST' and path=='/api/cancel': lib.cancel(data.get('id'))
            elif method=='POST' and path=='/api/read': lib.mark_read()
            elif method=='POST' and path=='/api/import': result=lib.import_books(data.get('csv'))
            elif method=='POST' and path=='/api/backup': lib.db.backup()
            elif method=='POST' and path=='/api/restore': lib.db.restore()
            else: return respond(404,{'error':'Not found.'})
            return respond(200,{'result':result})
        return respond(404,{'error':'Not found.'})
    except (ValueError,TypeError,KeyError) as e: return respond(400,{'error':str(e) if isinstance(e,ValueError) and not isinstance(e,json.JSONDecodeError) else 'Invalid request data.'})
    except (sqlite3.Error,OSError):
        logging.exception('Database or file operation failed')
        return respond(500,{'error':'Storage operation failed. Check the diagnostics log.'})

def create_wsgi(lib):
    def application(environ,start_response):
        method=environ['REQUEST_METHOD']; host=environ.get('HTTP_HOST',''); origin=environ.get('HTTP_ORIGIN','')
        if host.split(':')[0] not in ('127.0.0.1','localhost') or (origin and origin!=f'http://{host}'):
            status,headers,body=respond(403,{'error':'Local access only.'})
        else:
            try: size=int(environ.get('CONTENT_LENGTH') or 0)
            except ValueError: size=-1
            if not 0<=size<=1_200_000: status,headers,body=respond(413,{'error':'Request too large.'})
            else: status,headers,body=dispatch(lib,method,environ['PATH_INFO'],environ['wsgi.input'].read(size),environ.get('CONTENT_TYPE',''))
        from http import HTTPStatus
        start_response(f'{status} {HTTPStatus(status).phrase}',headers)
        return [body]
    return application

def create_flask(lib):
    from flask import Flask, request, Response
    app=Flask(__name__,static_folder=None)
    app.config['MAX_CONTENT_LENGTH']=1_200_000
    @app.route('/',defaults={'path':''},methods=['GET','POST','PUT','DELETE'])
    @app.route('/<path:path>',methods=['GET','POST','PUT','DELETE'])
    def route(path):
        host=request.host; origin=request.headers.get('Origin')
        if host.split(':')[0] not in ('127.0.0.1','localhost') or (origin and origin!=f'http://{host}'):
            result=respond(403,{'error':'Local access only.'})
        else: result=dispatch(lib,request.method,'/'+path,request.get_data(),request.content_type or '')
        status,headers,body=result
        return Response(body,status=status,headers=dict(headers))
    return app

def main():
    parser=argparse.ArgumentParser(description='BIBLIO local server')
    parser.add_argument('--port',type=int,default=5000)
    parser.add_argument('--open',action='store_true')
    parser.add_argument('--offline',action='store_true')
    parser.add_argument('--database',type=Path,default=ROOT/'data/library.sqlite3')
    args=parser.parse_args()
    args.database.parent.mkdir(parents=True,exist_ok=True)
    logging.basicConfig(filename=args.database.parent/'biblio.log',level=logging.INFO,format='%(asctime)s %(levelname)s %(message)s')
    db=Database(args.database); lib=Library(db)
    try:
        if not args.offline:
            try: server_app=create_flask(lib)
            except ImportError: server_app=None
        else: server_app=None
        if server_app is not None:
            from werkzeug.serving import make_server as flask_server
            server=flask_server('127.0.0.1',args.port,server_app)
            engine='Flask'
        else:
            server=make_server('127.0.0.1',args.port,create_wsgi(lib))
            engine='Python local server'
        url=f'http://127.0.0.1:{server.server_port}'
        print(f'BIBLIO | {engine} | {url}',flush=True)
        if args.open: threading.Timer(.3,lambda:webbrowser.open(url)).start()
        try: server.serve_forever()
        except KeyboardInterrupt: pass
        finally: server.server_close()
    finally: db.close()

if __name__=='__main__': main()
