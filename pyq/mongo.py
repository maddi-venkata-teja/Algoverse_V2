"""Run once, next to app.py and store.py:  python convert_to_mongo.py"""
import re
import shutil

src = open("app.py", encoding="utf-8").read()


def sub(pattern, repl, flags=0):
    global src
    src, n = re.subn(pattern, repl, src, flags=flags)
    if not n:
        raise SystemExit(f"Not found, app.py left unchanged: {pattern}")


def swap(old, new):
    sub(re.escape(old), lambda m: new)


sub(r"from flask_sqlalchemy import SQLAlchemy\nfrom sqlalchemy import func\nfrom sqlalchemy.exc import IntegrityError\n",
    "from store import DuplicateKeyError, Row as UserProblem, User\n")
sub(r'app\.config\["SQLALCHEMY_\w+"\] = .*\n', "")
swap("db = SQLAlchemy(app)\n", "")
sub(r"# -{70,}\n# Models\n.*?(?=# -{70,}\n# Stats helpers)", "", re.S)
sub(r"clash = User\.query\.filter\(.*?\.first\(\)",
    "other = User.find_one(lc_lower=lc_username.lower())\n        clash = other and other.id != user.id", re.S)
sub(r"db\.session\.commit\(\)(?=\n    user\.sync_info)",
    "user.save()\n    for row in existing.values():\n        row.save()")
sub(r'db\.session\.commit\(\)(?=\n    return jsonify\(\{"status": "success"\}\))',
    'if data.get("solved"):\n        row.save()')
swap("db.session.delete(row)", "row.delete()")
swap("db.session.commit()", "user.save()")
sub(r"\n[ \t]*db\.session\.add\(\w+\)", "")
sub(r"\n[ \t]*db\.session\.rollback\(\)", "")
swap("except IntegrityError:", "except DuplicateKeyError:")
sub(r"db\.session\.get\(User, (\w+)\)", r"User.get(\1)")
sub(r"\.query\.filter_by\((.*?)\)\.first\(\)", r".find_one(\1)")
sub(r"\.query\.filter_by\((.*?)\)\.all\(\)", r".find(\1)")
sub(r"\.query\.all\(\)", ".find()")
sub(r"<int:user_id>", "<user_id>")

if "db.session" in src or ".query." in src:
    raise SystemExit("Some SQL code remains, app.py left unchanged.")
compile(src, "app.py", "exec")
shutil.copy("app.py", "app_sqlite_backup.py")
open("app.py", "w", encoding="utf-8").write(src)
print("Done. app.py now uses MongoDB.")