#!/usr/bin/env python3
"""Reference reader/validator for pack v2 — reverse (ring search) + forward (street text index).
Mirrors the intended on-device Kotlin logic so the algorithm is locked before porting."""
import struct, sys, math, re

# Fixed deaccent map (same set the Kotlin port will use — no unicodedata, so both match exactly).
_DEACCENT = str.maketrans({
    "ä":"a","à":"a","â":"a","á":"a","ã":"a","å":"a",
    "ö":"o","ò":"o","ô":"o","ó":"o","õ":"o",
    "ü":"u","ù":"u","û":"u","ú":"u",
    "ë":"e","è":"e","ê":"e","é":"e",
    "ï":"i","ì":"i","î":"i","í":"i",
    "ç":"c","ñ":"n","ÿ":"y","œ":"oe","æ":"ae","ß":"ss",
})
def norm(s): return s.lower().translate(_DEACCENT)
def tokens(s): return [t for t in re.split(r"[^0-9a-z]+", norm(s)) if t]

def lv95_to_wgs84(e, n):
    y = (e - 2600000) / 1_000_000
    x = (n - 1200000) / 1_000_000
    lon = (2.6779094 + 4.728982*y + 0.791484*y*x + 0.1306*y*x*x - 0.0436*y**3)
    lat = (16.9023892 + 3.238272*x - 0.270978*y*y - 0.002528*x*x
           - 0.0447*y*y*x - 0.0140*x**3)
    return lat * 100/36, lon * 100/36

class Pack:
    def __init__(self, path):
        self.b = b = open(path, "rb").read()
        assert b[:4] == b"SADB"
        self.version, self.cell = struct.unpack_from("<HH", b, 4)
        assert self.version == 2, self.version
        self.origin_e, self.origin_n = struct.unpack_from("<ii", b, 8)
        self.nx, self.ny = struct.unpack_from("<HH", b, 16)
        self.n_streets, self.n_loc, self.n_rec = struct.unpack_from("<III", b, 20)
        (self.off_streets, self.off_loc, self.off_grid, self.off_rec,
         self.off_spo, self.off_sp) = struct.unpack_from("<IIIIII", b, 32)
        self._street_norm = None

    def _string(self, base, count, i):
        o0 = struct.unpack_from("<I", self.b, base + i*4)[0]
        o1 = struct.unpack_from("<I", self.b, base + (i+1)*4)[0]
        blob = base + (count + 1) * 4
        return self.b[blob + o0: blob + o1].decode("utf-8")

    def street(self, i): return self._string(self.off_streets, self.n_streets, i)
    def locality(self, i): return self._string(self.off_loc, self.n_loc, i)

    def _record(self, off):
        de, dn, sid, lid, nl = struct.unpack_from("<IIIHB", self.b, off)
        num = self.b[off+15: off+15+nl].decode("utf-8")
        return self.origin_e + de, self.origin_n + dn, sid, lid, num

    # ---- reverse (unchanged algorithm, absolute coords now) ----
    def reverse(self, e, n, max_ring=25):
        cx0 = (e - self.origin_e)//self.cell; cy0 = (n - self.origin_n)//self.cell
        best=None; best_d2=None; ring=0
        while ring <= max_ring:
            for cx in range(cx0-ring, cx0+ring+1):
                for cy in range(cy0-ring, cy0+ring+1):
                    if ring>0 and cx0-ring<cx<cx0+ring and cy0-ring<cy<cy0+ring: continue
                    if not (0<=cx<self.nx and 0<=cy<self.ny): continue
                    c = cy*self.nx+cx
                    p = self.off_rec + struct.unpack_from("<I", self.b, self.off_grid+c*4)[0]
                    stop = self.off_rec + struct.unpack_from("<I", self.b, self.off_grid+(c+1)*4)[0]
                    while p < stop:
                        re_, rn, sid, lid, num = self._record(p)
                        d2 = (re_-e)**2 + (rn-n)**2
                        if best_d2 is None or d2 < best_d2:
                            best_d2=d2; best=(sid,lid,num)
                        p += 15 + self.b[p+14]
            if best is not None and ring>=1: break
            ring += 1
        if best is None: return None
        sid,lid,num = best
        return {"street": (self.street(sid)+" "+num).strip(), "locality": self.locality(lid)}

    # ---- forward search ----
    def _streets_norm(self):
        if self._street_norm is None:
            self._street_norm = [norm(self.street(i)) for i in range(self.n_streets)]
        return self._street_norm

    def _postings(self, sid):
        a = struct.unpack_from("<I", self.b, self.off_spo + sid*4)[0]
        z = struct.unpack_from("<I", self.b, self.off_spo + (sid+1)*4)[0]
        base = self.off_sp
        return [struct.unpack_from("<I", self.b, base + k*4)[0] for k in range(a, z)]

    def search(self, query, near=None, limit=8, max_records=20000):
        toks = tokens(query)
        if not toks: return []
        zips = [t for t in toks if re.fullmatch(r"\d{4}", t)]
        num = next((t for t in toks if re.fullmatch(r"\d{1,3}[a-z]?|\d+[a-z]", t)), None)
        words = [t for t in toks if re.search("[a-z]", t)]

        # 1) score streets by how many query words prefix a name token
        snorm = self._streets_norm()
        cand = []
        for sid, nm in enumerate(snorm):
            nt = nm.split()
            matched = sum(1 for w in words if any(t.startswith(w) for t in nt))
            if matched == 0: continue
            starts = 1 if (words and nt and nt[0].startswith(words[0])) else 0
            cand.append((matched*2 + starts, -len(nm), sid))
        cand.sort(reverse=True)
        cand = cand[:60]

        # 2) walk postings of candidate streets, filter/score records
        results = []
        scanned = 0
        for sscore, _, sid in cand:
            for off in self._postings(sid):
                if scanned >= max_records: break
                scanned += 1
                e, n, _sid, lid, rnum = self._record(self.off_rec + off)
                loc = self.locality(lid); locn = norm(loc)
                score = sscore
                loctoks = locn.split()
                if zips and any(loc[:4] == z for z in zips): score += 6
                # locality (town) word match — a strong signal for disambiguation
                for w in words:
                    if w in loctoks: score += 5
                if num:
                    rn = norm(rnum)
                    if rn == num: score += 4
                    elif rn.startswith(num): score += 1
                if near is not None:
                    lat, lon = lv95_to_wgs84(e, n)
                    d = (lat-near[0])**2 + (lon-near[1])**2
                    score += max(0.0, 1.0 - d*300)   # small proximity nudge
                results.append((score, sid, e, n, lid, rnum))
            if scanned >= max_records: break

        results.sort(key=lambda r: r[0], reverse=True)
        out, seen = [], set()
        for score, sid, e, n, lid, rnum in results:
            key = (sid, rnum, lid)
            if key in seen: continue
            seen.add(key)
            lat, lon = lv95_to_wgs84(e, n)
            out.append({"street": (self.street(sid)+" "+rnum).strip(),
                        "locality": self.locality(lid),
                        "lat": round(lat,6), "lon": round(lon,6)})
            if len(out) >= limit: break
        return out

if __name__ == "__main__":
    p = Pack(sys.argv[1])
    print(f"v{p.version} streets={p.n_streets} records={p.n_rec}")
    print("reverse(Zurich HB):", p.reverse(2683188, 1248102))
    for q in ["bahnhofstrasse 10 zurich", "genferstrasse zurich", "rue du rhone geneve", "bundesplatz 3 bern"]:
        print(f"\nsearch {q!r}:")
        for r in p.search(q, near=(46.95, 7.44)):
            print("  ", r["street"], "|", r["locality"], "|", r["lat"], r["lon"])
