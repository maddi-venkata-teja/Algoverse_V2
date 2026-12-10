import os
from datetime import datetime

from bson import ObjectId
from bson.errors import InvalidId
from dotenv import load_dotenv
from pymongo import MongoClient
from pymongo.errors import DuplicateKeyError  # re-exported for app.py

load_dotenv()
mdb = MongoClient(os.environ["MONGODB_URI"])[os.getenv("MONGODB_DB", "leetcode_tracker")]
mdb.users.create_index("google_sub", unique=True)
mdb.users.create_index("email", unique=True)
mdb.users.create_index("lc_lower", unique=True, sparse=True)
mdb.progress.create_index([("user_id", 1), ("problem_id", 1)], unique=True)


class Doc:
    fields = {}

    def __init__(self, _id=None, **data):
        self.id = str(_id) if _id else None
        for name, default in self.fields.items():
            setattr(self, name, data.get(name, default))

    def to_dict(self):
        return {name: getattr(self, name) for name in self.fields}

    def save(self):
        if self.id:
            self.collection.replace_one({"_id": ObjectId(self.id)}, self.to_dict())
        else:
            self.id = str(self.collection.insert_one(self.to_dict()).inserted_id)

    def delete(self):
        if self.id:
            self.collection.delete_one({"_id": ObjectId(self.id)})

    @classmethod
    def find(cls, **query):
        return [cls(**d) for d in cls.collection.find(query)]

    @classmethod
    def find_one(cls, **query):
        d = cls.collection.find_one(query)
        return cls(**d) if d else None


class User(Doc):
    collection = mdb.users
    fields = {"google_sub": None, "email": None, "name": None, "leetcode_username": None,
              "verification_code": None, "is_leetcode_verified": False, "total_solved": 0,
              "easy_solved": 0, "medium_solved": 0, "hard_solved": 0, "last_synced": None}

    def to_dict(self):
        data = super().to_dict()
        if self.leetcode_username:
            data["lc_lower"] = self.leetcode_username.lower()
        return data

    @classmethod
    def get(cls, user_id):
        try:
            return cls.find_one(_id=ObjectId(user_id))
        except (InvalidId, TypeError):
            return None

    @property
    def progress(self):
        return Row.find(user_id=self.id)

    @property
    def is_admin(self):
        admins = os.getenv("ADMIN_EMAILS", "").lower().split(",")
        return self.email.lower() in [a.strip() for a in admins]


class Row(Doc):
    collection = mdb.progress
    fields = {"user_id": None, "problem_id": None, "self_marked": False, "verified": False,
              "marked_at": None, "verified_at": None}