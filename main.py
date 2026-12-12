"""Mandatory command-line interface."""
from pathlib import Path
import json
import sqlite3
from patterns import Database, BookFactory
from library import Library

ROOT=Path(__file__).resolve().parent

def book_input():
    return dict(title=input('Title: '),author=input('Author: '),category=input('Category (Textbook/Novel/Reference/Journal/Other): '),isbn=input('ISBN (optional): '),copies=int(input('Copies: ')))

def display(rows):
    for row in rows: print(' | '.join(f'{k}: {v}' for k,v in row.items() if v is not None))
    if not rows: print('No records.')

def run(lib):
    menu='''\n================ BIBLIO ================
1 Add book       2 View/search books
3 Edit book      4 Delete book
5 Add member     6 View members
7 Borrow         8 Return
9 Reserve        10 Cancel reservation
11 Loans         12 Reservations
13 Notifications 14 Reports
15 Import CSV    16 Backup
17 Restore       18 Edit member
19 Delete member 20 Mark notifications read
0 Exit'''
    while True:
        try:
            print(menu); choice=input('Choose: ').strip()
            if choice=='0': return
            if choice=='1': print('Book ID:',lib.book(book_input()))
            elif choice=='2':
                q=input('Search (blank for all): ').casefold(); display([b for b in lib.state()['books'] if q in ' '.join(str(v) for v in b.values()).casefold()])
            elif choice=='3': lib.book(book_input(),int(input('Book ID: ')))
            elif choice=='4': lib.delete_book(int(input('Book ID: ')))
            elif choice=='5': print('Member ID:',lib.member(dict(name=input('Name: '),email=input('Email: '))))
            elif choice=='6': display(lib.state()['members'])
            elif choice=='7': print('Loan ID:',lib.borrow(int(input('Book ID: ')),int(input('Member ID: ')),input('Due date YYYY-MM-DD (blank = 14 days): ')))
            elif choice=='8': print('Fine: INR',lib.return_book(int(input('Loan ID: '))))
            elif choice=='9': print('Reservation ID:',lib.reserve(int(input('Book ID: ')),int(input('Member ID: '))))
            elif choice=='10': lib.cancel(int(input('Reservation ID: ')))
            elif choice=='11': display(lib.state()['loans'])
            elif choice=='12': display(lib.state()['reservations'])
            elif choice=='13': display(lib.state()['notifications'])
            elif choice=='14':
                kind=input('books/members/loans/reservations: '); report=lib.export(kind); path=ROOT/'reports'/f'{kind}.csv'; path.parent.mkdir(exist_ok=True); path.write_bytes(report); print(path)
            elif choice=='15': print('Imported:',lib.import_books(Path(input('CSV file path: ')).read_text(encoding='utf-8-sig')))
            elif choice=='16': lib.db.backup(); print(lib.db.backup_path)
            elif choice=='17':
                if input('Restore previous backup? Type RESTORE: ')=='RESTORE': lib.db.restore()
            elif choice=='18': lib.member(dict(name=input('Name: '),email=input('Email: ')),int(input('Member ID: ')))
            elif choice=='19': lib.delete_member(int(input('Member ID: ')))
            elif choice=='20': lib.mark_read()
            else: print('Choose a menu option.')
        except (ValueError,OSError,sqlite3.Error) as e: print(f'Error: {e}')
        except (EOFError,KeyboardInterrupt): return

if __name__=='__main__':
    db=Database(ROOT/'data/library.sqlite3')
    try: run(Library(db))
    finally: db.close()
