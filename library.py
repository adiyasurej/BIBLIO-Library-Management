"""Transactional business logic shared by CLI and web."""
import csv
import io
import re
import sqlite3
from datetime import date, timedelta
from contextlib import contextmanager
from patterns import BookFactory, EventBus, NotificationObserver, AuditObserver

FINE_PER_DAY = 5
BOOK_SQL = '''SELECT b.*, b.copies-(SELECT count(*) FROM loans l WHERE l.book_id=b.id AND l.returned IS NULL) available,
(SELECT count(*) FROM reservations r WHERE r.book_id=b.id AND r.status='waiting') waiting FROM books b'''
LOAN_SQL = '''SELECT l.*,b.title,m.name FROM loans l JOIN books b ON l.book_id=b.id JOIN members m ON l.member_id=m.id'''
RES_SQL = '''SELECT r.*,b.title,m.name FROM reservations r JOIN books b ON r.book_id=b.id JOIN members m ON r.member_id=m.id'''

def one(c, table, id):
    r = c.execute(f'SELECT * FROM {table} WHERE id=?',(id,)).fetchone()
    if r is None: raise ValueError(f'{table.rstrip("s").capitalize()} not found.')
    return r

def valid_id(value):
    if type(value) is not int or value < 1: raise ValueError('Select a valid record.')
    return value

def parse_date(value):
    try:
        result = date.fromisoformat(value)
        if result.isoformat() != value: raise ValueError
        return result
    except (TypeError, ValueError): raise ValueError('Use a valid date (YYYY-MM-DD).') from None

class Library:
    def __init__(self, db, clock=date.today):
        self.db = db
        self.clock = clock
        self.events = EventBus()
        self.events.subscribe(NotificationObserver())
        self.events.subscribe(AuditObserver())

    @contextmanager
    def write(self):
        try:
            with self.db.transaction() as c: yield c
        except sqlite3.IntegrityError as e:
            if 'UNIQUE' in str(e): raise ValueError('This ISBN, email or active record already exists.') from e
            if 'FOREIGN KEY' in str(e): raise ValueError('This record has borrowing or reservation history and cannot be deleted.') from e
            raise ValueError('The change violates a database constraint.') from e

    def book(self, data, id=None):
        b = BookFactory.create(data.get('category'),data.get('title'),data.get('author'),data.get('isbn',''),data.get('copies',1))
        values = (b.title,b.author,b.isbn,b.category,b.copies)
        with self.write() as c:
            if id is None:
                id = c.execute('INSERT INTO books(title,author,isbn,category,copies) VALUES(?,?,?,?,?)',values).lastrowid
            else:
                one(c,'books',valid_id(id))
                active = c.execute('SELECT count(*) FROM loans WHERE book_id=? AND returned IS NULL',(id,)).fetchone()[0]
                if b.copies < active: raise ValueError('Copies cannot be fewer than active loans.')
                c.execute('UPDATE books SET title=?,author=?,isbn=?,category=?,copies=? WHERE id=?',(*values,id))
                self._available_event(c,id,b.title)
            self.events.publish(c,'catalogue',f'Book saved: {b.title}')
        return id

    def delete_book(self,id):
        with self.write() as c:
            b = one(c,'books',valid_id(id))
            c.execute('DELETE FROM books WHERE id=?',(id,))
            self.events.publish(c,'catalogue',f'Book removed: {b["title"]}')

    def member(self,data,id=None):
        name,email = data.get('name'),data.get('email')
        if not isinstance(name,str) or not 1<=len(name.strip())<=150: raise ValueError('Enter a member name.')
        if not isinstance(email,str) or len(email)>254 or not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',email.strip()): raise ValueError('Enter a valid email address.')
        with self.write() as c:
            if id is None:
                id=c.execute('INSERT INTO members(name,email) VALUES(?,?)',(name.strip(),email.strip())).lastrowid
            else:
                one(c,'members',valid_id(id))
                c.execute('UPDATE members SET name=?,email=? WHERE id=?',(name.strip(),email.strip(),id))
            self.events.publish(c,'member',f'Member saved: {name.strip()}')
        return id

    def delete_member(self,id):
        with self.write() as c:
            m=one(c,'members',valid_id(id))
            c.execute('DELETE FROM members WHERE id=?',(id,))
            self.events.publish(c,'member',f'Member removed: {m["name"]}')

    def _inventory(self,c,bid):
        b=one(c,'books',valid_id(bid))
        available=b['copies']-c.execute('SELECT count(*) FROM loans WHERE book_id=? AND returned IS NULL',(bid,)).fetchone()[0]
        queue=c.execute("SELECT * FROM reservations WHERE book_id=? AND status='waiting' ORDER BY id",(bid,)).fetchall()
        return b,available,queue

    def _available_event(self,c,bid,title):
        _,available,queue=self._inventory(c,bid)
        for r in queue[:available]:
            m=one(c,'members',r['member_id'])
            self.events.publish(c,'availability',f'{title} is available for {m["name"]}.',f'ready:{r["id"]}')

    def borrow(self,bid,mid,due=None):
        today=self.clock()
        due=parse_date(due) if due else today+timedelta(days=14)
        if due<today: raise ValueError('Return deadline cannot be in the past.')
        with self.write() as c:
            b,available,queue=self._inventory(c,bid)
            m=one(c,'members',valid_id(mid))
            if available<=0: raise ValueError('No copies are available. Create a reservation instead.')
            if c.execute('SELECT 1 FROM loans WHERE book_id=? AND member_id=? AND returned IS NULL',(bid,mid)).fetchone(): raise ValueError('This member already has an active loan for this book.')
            position=next((i for i,r in enumerate(queue) if r['member_id']==mid),None)
            if (position is None and available<=len(queue)) or (position is not None and position>=available):
                raise ValueError('Available copies are reserved for earlier requests.')
            lid=c.execute('INSERT INTO loans(book_id,member_id,borrowed,due) VALUES(?,?,?,?)',(bid,mid,today.isoformat(),due.isoformat())).lastrowid
            if position is not None:
                c.execute("UPDATE reservations SET status='fulfilled' WHERE id=?",(queue[position]['id'],))
            self.events.publish(c,'borrow',f'{m["name"]} borrowed {b["title"]}; due {due.isoformat()}.')
            return lid

    def return_book(self,id):
        today=self.clock()
        with self.write() as c:
            l=one(c,'loans',valid_id(id))
            if l['returned']: raise ValueError('This loan has already been returned.')
            if today<parse_date(l['borrowed']): raise ValueError('Return date cannot precede borrowing date.')
            fine=max(0,(today-parse_date(l['due'])).days)*FINE_PER_DAY
            c.execute('UPDATE loans SET returned=?,fine=? WHERE id=?',(today.isoformat(),fine,id))
            b=one(c,'books',l['book_id'])
            self.events.publish(c,'return',f'{b["title"]} returned. Fine: ₹{fine}.')
            self._available_event(c,b['id'],b['title'])
            return fine

    def reserve(self,bid,mid):
        with self.write() as c:
            b,_,_=self._inventory(c,bid)
            m=one(c,'members',valid_id(mid))
            if c.execute('SELECT 1 FROM loans WHERE book_id=? AND member_id=? AND returned IS NULL',(bid,mid)).fetchone(): raise ValueError('This member already holds the book.')
            rid=c.execute('INSERT INTO reservations(book_id,member_id) VALUES(?,?)',(bid,mid)).lastrowid
            self.events.publish(c,'reservation',f'{m["name"]} reserved {b["title"]}.')
            self._available_event(c,bid,b['title'])
            return rid

    def cancel(self,id):
        with self.write() as c:
            r=one(c,'reservations',valid_id(id))
            if r['status']!='waiting': raise ValueError('Only waiting reservations can be cancelled.')
            c.execute("UPDATE reservations SET status='cancelled' WHERE id=?",(id,))
            b=one(c,'books',r['book_id'])
            self.events.publish(c,'reservation',f'Reservation cancelled: {b["title"]}.')
            self._available_event(c,b['id'],b['title'])

    def scan_overdue(self):
        today=self.clock().isoformat()
        with self.db.lock:
            rows=self.db.query(LOAN_SQL+" WHERE l.returned IS NULL AND l.due<? AND NOT EXISTS(SELECT 1 FROM notifications n WHERE n.event_key='overdue:'||l.id)",(today,))
            if rows:
                with self.db.transaction() as c:
                    for r in rows: self.events.publish(c,'overdue',f'{r["title"]} is overdue for {r["name"]} (due {r["due"]}).',f'overdue:{r["id"]}')

    def mark_read(self):
        with self.db.transaction() as c: c.execute('UPDATE notifications SET seen=1 WHERE seen=0')

    def state(self):
        with self.db.lock:
            self.scan_overdue()
            books=self.db.query(BOOK_SQL+' ORDER BY b.id DESC')
            loans=self.db.query(LOAN_SQL+' ORDER BY l.id DESC')
            today=self.clock()
            for l in loans:
                l['status']='returned' if l['returned'] else 'overdue' if l['due']<today.isoformat() else 'active'
                l['current_fine']=l['fine'] if l['returned'] else max(0,(today-parse_date(l['due'])).days)*FINE_PER_DAY
            return dict(books=books,members=self.db.query('SELECT * FROM members ORDER BY name COLLATE NOCASE'),loans=loans,reservations=self.db.query(RES_SQL+' ORDER BY r.id'),notifications=self.db.query('SELECT * FROM notifications ORDER BY id DESC LIMIT 300'),audit=self.db.query('SELECT * FROM audit ORDER BY id DESC LIMIT 100'),today=today.isoformat(),backup=self.db.backup_path.exists(),fine_rate=FINE_PER_DAY)

    def import_books(self, text):
        if not isinstance(text,str) or len(text)>1_000_000: raise ValueError('Select a CSV file under 1 MB.')
        reader=csv.DictReader(io.StringIO(text.lstrip('\ufeff')))
        if not {'title','author','category','copies'}<=set(reader.fieldnames or []): raise ValueError('CSV columns: title, author, category, copies, isbn (optional).')
        books=[]
        for i,row in enumerate(reader,2):
            try: books.append(BookFactory.create(row['category'],row['title'],row['author'],row.get('isbn') or '',int(row['copies'])))
            except (ValueError,TypeError) as e: raise ValueError(f'CSV row {i}: {e}') from e
        if not books: raise ValueError('The CSV contains no books.')
        with self.write() as c:
            c.executemany('INSERT INTO books(title,author,isbn,category,copies) VALUES(?,?,?,?,?)',[(b.title,b.author,b.isbn,b.category,b.copies) for b in books])
            self.events.publish(c,'catalogue',f'Imported {len(books)} books.')
        return len(books)

    def export(self,kind):
        if kind not in ('books','members','loans','reservations'): raise ValueError('Unknown report.')
        fields={'books':['id','title','author','isbn','category','copies','available','waiting'],'members':['id','name','email'],'loans':['id','title','name','borrowed','due','returned','status','current_fine'],'reservations':['id','title','name','created','status'] }[kind]
        rows=self.state()[kind]
        stream=io.StringIO(newline='')
        writer=csv.DictWriter(stream,fieldnames=fields,extrasaction='ignore')
        writer.writeheader()
        for row in rows:
            writer.writerow({k:("'"+v if isinstance(v,str) and v.lstrip().startswith(('=','+','-','@','\t','\r')) else v) for k,v in row.items()})
        return stream.getvalue().encode('utf-8-sig')
