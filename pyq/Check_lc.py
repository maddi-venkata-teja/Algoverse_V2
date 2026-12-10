import sys, json, requests
u = sys.argv[1]
H = {"Content-Type": "application/json", "Referer": "https://leetcode.com", "Origin": "https://leetcode.com",
     "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"}
q = "query($username:String!,$limit:Int!){ recentAcSubmissionList(username:$username,limit:$limit){ id title titleSlug timestamp } }"
r = requests.post("https://leetcode.com/graphql", json={"query": q, "variables": {"username": u, "limit": 20}}, headers=H, timeout=15)
print("HTTP", r.status_code); print(r.text[:1500])