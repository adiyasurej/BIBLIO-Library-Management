"""Required design patterns: Factory, Observer and Singleton."""
from dataclasses import dataclass
from pathlib import Path
from threading import RLock
from contextlib import contextmanager, closing
import sqlite3
import logging
import os
import tempfile

@dataclass(frozen=True)
class Book:
    title: str
    author: str
    isbn: str | None
    copies: int
    category: str

class Textbook(Book): pass
class Novel(Book): pass
class Reference(Book): pass
class Journal(Book): pass
class Other(Book): pass

class BookFactory:
    TYPES = {'Textbook': Textbook, 'Novel': Novel, 'Reference': Reference,
             'Journal': Journal, 'Other': Other}

    @classmethod
    def create(cls, category, title, author, isbn='', copies=1):
        if category not in cls.TYPES:
            raise ValueError('Choose a valid category.')
        if not isinstance(title, str) or not title.strip() or len(title.strip()) > 250:
            raise ValueError('Enter a book title (1–250 characters).')
        if not isinstance(author, str) or not author.strip() or len(author.strip()) > 150:
            raise ValueError('Enter an author (1–150 characters).')
        if type(copies) is not int or not 1 <= copies <= 100000:
            raise ValueError('Copies must be an integer from 1 to 100000.')
        if not isinstance(isbn, str):
            raise ValueError('Invalid ISBN.')
        isbn = isbn.replace('-', '').replace(' ', '').upper()
        if isbn:
            valid10 = (len(isbn) == 10 and isbn[:9].isascii() and isbn[:9].isdigit()
                       and isbn[-1] in '0123456789X' and
                       sum((10-i)*(10 if c=='X' else int(c)) for i,c in enumerate(isbn)) % 11 == 0)
            valid13 = (len(isbn) == 13 and isbn.isascii() and isbn.isdigit()
                       and sum(int(c)*(1 if i%2==0 else 3) for i,c in enumerate(isbn)) % 10 == 0)
            if not (valid10 or valid13): raise ValueError('Enter a valid ISBN-10 or ISBN-13.')
        return cls.TYPES[category](title.strip(), author.strip(), isbn or None, copies, category)

class EventBus:
    def __init__(self): self.observers = []
    def subscribe(self, observer): self.observers.append(observer)
    def publish(self, connection, event, message, key=None):
        for observer in self.observers:
            observer.update(connection, event, message, key)

class NotificationObserver:
    def update(self, connection, event, message, key=None):
        if event in ('catalogue', 'member'): return
        connection.execute('INSERT OR IGNORE INTO notifications(kind,message,event_key) VALUES(?,?,?)', (event,message,key))

class AuditObserver:
    def update(self, connection, event, message, key=None):
        connection.execute('INSERT INTO audit(kind,message) VALUES(?,?)', (event,message))

SCHEMA = '''
CREATE TABLE IF NOT EXISTS books(id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, author TEXT NOT NULL, isbn TEXT UNIQUE, category TEXT NOT NULL, copies INTEGER NOT NULL CHECK(copies>0));
CREATE TABLE IF NOT EXISTS members(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, email TEXT NOT NULL COLLATE NOCASE UNIQUE);
CREATE TABLE IF NOT EXISTS loans(id INTEGER PRIMARY KEY AUTOINCREMENT, book_id INTEGER NOT NULL REFERENCES books(id), member_id INTEGER NOT NULL REFERENCES members(id), borrowed TEXT NOT NULL, due TEXT NOT NULL, returned TEXT, fine INTEGER NOT NULL DEFAULT 0);
CREATE UNIQUE INDEX IF NOT EXISTS active_loan ON loans(book_id,member_id) WHERE returned IS NULL;
CREATE TABLE IF NOT EXISTS reservations(id INTEGER PRIMARY KEY AUTOINCREMENT, book_id INTEGER NOT NULL REFERENCES books(id), member_id INTEGER NOT NULL REFERENCES members(id), created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, status TEXT NOT NULL DEFAULT 'waiting' CHECK(status IN ('waiting','fulfilled','cancelled')));
CREATE UNIQUE INDEX IF NOT EXISTS active_reservation ON reservations(book_id,member_id) WHERE status='waiting';
CREATE TABLE IF NOT EXISTS notifications(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, message TEXT NOT NULL, event_key TEXT UNIQUE, created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, seen INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, message TEXT NOT NULL, created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS loan_due ON loans(due,returned);
PRAGMA user_version=1;
'''

class Database:
    """One shared connection per canonical database path in each process."""
    _instances = {}
    _guard = RLock()
    def __new__(cls, path):
        path = Path(path).resolve()
        with cls._guard:
            if path not in cls._instances:
                self = super().__new__(cls)
                self.path = path
                self.backup_path = path.with_name('library.backup.sqlite3')
                self.lock = RLock()
                path.parent.mkdir(parents=True, exist_ok=True)
                self.connection = sqlite3.connect(path, check_same_thread=False, timeout=10)
                self.connection.row_factory = sqlite3.Row
                self.connection.execute('PRAGMA foreign_keys=ON')
                self.connection.executescript(SCHEMA)
                cls._instances[path] = self
            return cls._instances[path]

    def _snapshot(self, destination):
        fd, name = tempfile.mkstemp(dir=self.path.parent, suffix='.sqlite3')
        os.close(fd)
        try:
            with closing(sqlite3.connect(name)) as target:
                self.connection.backup(target)
            os.replace(name, destination)
        finally:
            Path(name).unlink(missing_ok=True)

    @contextmanager
    def transaction(self, backup=True):
        with self.lock:
            # Preserve previous committed data before modifying it.
            staged = self.path.with_name('library.staged.sqlite3')
            if backup: self._snapshot(staged)
            try:
                self.connection.execute('BEGIN IMMEDIATE')
                yield self.connection
                self.connection.commit()
                if backup:
                    try: os.replace(staged, self.backup_path)
                    except OSError: logging.exception('Could not rotate backup; previous backup retained')
            except BaseException:
                self.connection.rollback()
                raise
            finally:
                if backup:
                    try: staged.unlink(missing_ok=True)
                    except OSError: logging.exception('Could not clean staged backup')

    def query(self, sql, args=()):
        with self.lock:
            return [dict(row) for row in self.connection.execute(sql,args).fetchall()]

    def backup(self):
        with self.lock:
            self._snapshot(self.backup_path)
            return self.backup_path.read_bytes()

    def restore(self):
        with self.lock:
            if not self.backup_path.exists(): raise ValueError('No backup is available.')
            with closing(sqlite3.connect(self.backup_path.as_uri()+'?mode=ro', uri=True)) as source:
                if source.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                    raise ValueError('The backup is damaged.')
                if source.execute('PRAGMA user_version').fetchone()[0] != 1:
                    raise ValueError('Unsupported backup version.')
                for table in ('books','members','loans','reservations','notifications','audit'):
                    source.execute(f'SELECT * FROM {table} LIMIT 0')
                if source.execute('PRAGMA foreign_key_check').fetchone():
                    raise ValueError('The backup has invalid references.')
                self._snapshot(self.path.with_name('library.pre_restore.sqlite3'))
                source.backup(self.connection)

    def close(self):
        with self._guard, self.lock:
            if self._instances.get(self.path) is self:
                self.connection.close()
                self._instances.pop(self.path, None)
