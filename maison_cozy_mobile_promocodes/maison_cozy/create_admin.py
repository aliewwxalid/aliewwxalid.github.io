from getpass import getpass
from app import app
from db import get_db
from werkzeug.security import generate_password_hash
with app.app_context():
    db=get_db()
    if db.execute("SELECT id FROM users WHERE role='owner'").fetchone():
        print("Главный администратор уже существует.")
    else:
        name=input("Имя: ").strip()
        email=input("Email: ").strip().lower()
        password=getpass("Пароль (минимум 12 символов): ")
        if name and email and len(password)>=12:
            db.execute("INSERT INTO users(name,email,password_hash,role) VALUES(?,?,?,'owner')",
              (name,email,generate_password_hash(password)))
            db.commit()
            print("Главный администратор создан.")
        else: print("Проверьте поля и длину пароля.")
