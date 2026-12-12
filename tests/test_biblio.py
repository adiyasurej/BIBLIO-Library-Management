import csv
import io
import json
import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path
from patterns import Database,BookFactory,Textbook,Novel
from library import Library
from app import dispatch,create_flask,create_wsgi

class BiblioTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.db=Database(Path(self.tmp.name)/'library.sqlite3'); self.addCleanup(self.db.close)
        self.today=date(2026,12,12); self.lib=Library(self.db,lambda:self.today)
    def book(self,**kw): return self.lib.book(dict(title='Project completion and advanced design patterns',author='Author',category='Textbook',copies=1,**kw))
    def member(self,n=1): return self.lib.member(dict(name=f'Member {n}',email=f'member{n}@example.test'))
    def test_factory(self):
        self.assertIsInstance(BookFactory.create('Textbook','Title','Author'),Textbook)
        self.assertIsInstance(BookFactory.create('Novel','Title','Author'),Novel)
    def test_invalid_books(self):
        for args in [('Unknown','Title','Author','',1),('Textbook','','Author','',1),('Textbook','Title','Author','123',1),('Textbook','Title','Author','',True)]:
            with self.subTest(args=args), self.assertRaises(ValueError): BookFactory.create(*args)
    def test_isbn(self):
        self.assertEqual(BookFactory.create('Novel','Title','Author','978-0-306-40615-7').isbn,'9780306406157')
        self.assertEqual(BookFactory.create('Novel','Title','Author','0306406152').isbn,'0306406152')
    def test_singleton(self): self.assertIs(self.db,Database(self.db.path.parent/'./library.sqlite3'))
    def test_crud(self):
        b=self.book(); self.lib.book(dict(title='New title',author='New author',category='Novel',copies=3),b)
        self.assertEqual(self.lib.state()['books'][0]['copies'],3); self.lib.delete_book(b); self.assertEqual(self.lib.state()['books'],[])
    def test_duplicate_isbn(self):
        self.book(isbn='9780306406157')
        with self.assertRaises(ValueError): self.book(isbn='9780306406157')
    def test_member_crud(self):
        m=self.member(); self.lib.member(dict(name='Updated',email='updated@example.test'),m); self.assertEqual(self.lib.state()['members'][0]['name'],'Updated'); self.lib.delete_member(m); self.assertFalse(self.lib.state()['members'])
    def test_duplicate_member(self):
        self.member()
        with self.assertRaises(ValueError): self.member()
    def test_borrow_and_return(self):
        b,m=self.book(),self.member(); l=self.lib.borrow(b,m)
        self.assertEqual(self.lib.state()['books'][0]['available'],0)
        self.assertEqual(self.lib.state()['loans'][0]['due'],'2026-12-26')
        self.assertEqual(self.lib.return_book(l),0); self.assertEqual(self.lib.state()['books'][0]['available'],1)
        with self.assertRaises(ValueError): self.lib.return_book(l)
    def test_unavailable(self):
        b=self.book(); self.lib.borrow(b,self.member()); m=self.member(2)
        with self.assertRaises(ValueError): self.lib.borrow(b,m)
    def test_overdue_and_fine(self):
        l=self.lib.borrow(self.book(),self.member(),'2026-12-12'); self.today=date(2026,12,15)
        s=self.lib.state(); self.assertEqual(s['loans'][0]['current_fine'],15); self.assertEqual(s['loans'][0]['status'],'overdue')
        self.assertEqual(self.lib.return_book(l),15); self.today=date(2026,12,20); self.assertEqual(self.lib.state()['loans'][0]['current_fine'],15)
    def test_due_today_not_overdue(self):
        self.lib.borrow(self.book(),self.member(),'2026-12-12'); self.assertEqual(self.lib.state()['loans'][0]['status'],'active')
    def test_invalid_due(self):
        b,m=self.book(),self.member()
        for due in ['2026-12-11','2026-02-30']:
            with self.assertRaises(ValueError): self.lib.borrow(b,m,due)
    def test_fifo(self):
        b=self.book(); a,c,d=self.member(),self.member(2),self.member(3); l=self.lib.borrow(b,a); r=self.lib.reserve(b,c); self.lib.reserve(b,d); self.lib.return_book(l)
        with self.assertRaises(ValueError): self.lib.borrow(b,d)
        self.lib.borrow(b,c); self.assertEqual(self.lib.state()['reservations'][0]['status'],'fulfilled')
    def test_cancel_reservation(self):
        b=self.book(); m=self.member(); r=self.lib.reserve(b,m); self.lib.cancel(r); self.assertEqual(self.lib.state()['reservations'][0]['status'],'cancelled')
    def test_observer(self):
        self.lib.borrow(self.book(),self.member(),'2026-12-12'); self.today=date(2026,12,13); self.lib.state(); s=self.lib.state()
        self.assertEqual(sum(n['kind']=='overdue' for n in s['notifications']),1); self.assertTrue(any(a['kind']=='borrow' for a in s['audit'])); self.lib.mark_read(); self.assertTrue(all(n['seen'] for n in self.lib.state()['notifications']))
    def test_delete_history_restricted(self):
        b,m=self.book(),self.member(); self.lib.borrow(b,m)
        for fn,id in [(self.lib.delete_book,b),(self.lib.delete_member,m)]:
            with self.assertRaises(ValueError): fn(id)
    def test_reduce_copies(self):
        b=self.lib.book(dict(title='Book',author='Author',category='Other',copies=2)); self.lib.borrow(b,self.member()); self.lib.borrow(b,self.member(2))
        with self.assertRaises(ValueError): self.lib.book(dict(title='Book',author='Author',category='Other',copies=1),b)
    def test_import_atomic(self):
        text='title,author,category,copies,isbn\nGood,A,Novel,2,9780306406157\nDuplicate,B,Novel,1,9780306406157\n'
        with self.assertRaises(ValueError): self.lib.import_books(text)
        self.assertFalse(self.lib.state()['books']); self.assertEqual(self.lib.import_books('title,author,category,copies\nGood,A,Novel,2\n'),1)
    def test_export(self):
        self.lib.book(dict(title='=1+1',author='Author',category='Other',copies=1)); row=next(csv.DictReader(io.StringIO(self.lib.export('books').decode('utf-8-sig')))); self.assertEqual(row['title'],"'=1+1")
    def test_backup_restore(self):
        b=self.book(); self.db.backup(); self.lib.book(dict(title='Changed',author='A',category='Novel',copies=2),b); self.db.restore(); self.assertEqual(self.lib.state()['books'][0]['title'],'Project completion and advanced design patterns'); self.assertTrue(self.db.path.with_name('library.pre_restore.sqlite3').exists())
    def test_rejected_write_keeps_backup(self):
        self.book(isbn='9780306406157'); before=self.db.backup_path.read_bytes()
        with self.assertRaises(ValueError): self.book(isbn='9780306406157')
        self.assertEqual(before,self.db.backup_path.read_bytes())
    def test_persistence(self):
        self.book(); self.db.close(); self.db=Database(self.db.path); self.addCleanup(self.db.close); self.assertEqual(len(Library(self.db).state()['books']),1)
    def test_api(self):
        status,_,body=dispatch(self.lib,'POST','/api/books',json.dumps(dict(title='Book',author='A',category='Novel',copies=1)).encode(),'application/json'); self.assertEqual(status,200); self.assertEqual(json.loads(body)['result'],1)
        self.assertEqual(dispatch(self.lib,'GET','/api/state')[0],200); self.assertEqual(dispatch(self.lib,'POST','/api/books',b'{}','text/plain')[0],415); self.assertEqual(dispatch(self.lib,'POST','/api/books',b'{}','application/json')[0],400)
    def test_pages(self):
        for p in ['/','/books','/members','/loans','/reservations','/calendar','/notifications','/reports','/settings','/static/app.js','/static/style.css']:
            self.assertEqual(dispatch(self.lib,'GET',p)[0],200)
    def test_wsgi_origin(self):
        response=[]; app=create_wsgi(self.lib); app({'REQUEST_METHOD':'GET','HTTP_HOST':'127.0.0.1:5000','HTTP_ORIGIN':'http://evil.test'},lambda status,headers:response.append(status)); self.assertTrue(response[0].startswith('403'))
    def test_flask_adapter(self):
        try: import flask
        except ImportError: self.skipTest('Flask not installed')
        client=create_flask(self.lib).test_client(); self.assertEqual(client.get('/api/state').status_code,200); self.assertEqual(client.post('/api/books',json=dict(title='Book',author='Author',category='Novel',copies=1)).status_code,200)

if __name__=='__main__': unittest.main()
