"""Explicit recognition of a selected file region. Search reads saved boxes only."""
import json

from . import contents_ocr, ocr, policy, render, text_index

SCHEMA = """
CREATE TABLE IF NOT EXISTS results (
    key TEXT PRIMARY KEY, boxes TEXT NOT NULL, folded TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS regions (
    sha TEXT, page INTEGER, crop TEXT, engine TEXT, key TEXT REFERENCES results,
    PRIMARY KEY(sha,page,crop));
CREATE INDEX IF NOT EXISTS by_result ON regions(key);
"""


def relative(box, crop):
    x,y,w,h = crop
    l,t,r,b = box[:4]
    return [round(v,5) for v in (x+l*w,y+t*h,(r-l)*w,(b-t)*h)]


class Recognitions:
    def __init__(self, db, engine=contents_ocr):
        self.db,self.engine = db,engine
        self.token = ocr.engine_id(engine)

    def recognize(self, doc, options):
        no = options.page
        crop = tuple(options.clip or ocr.FULL)
        location = (doc.src.sha,no,json.dumps(crop))
        row = self.db.execute("""SELECT boxes FROM regions JOIN results USING(key)
                                 WHERE sha=? AND page=? AND crop=? AND engine=?""",
                              (*location,self.token)).fetchone()
        if row:
            boxes,reused = json.loads(row[0]),True
        else:
            png = render.page_png(doc.sheet(no),1500,options.clip)
            key,boxes,reused = ocr.recognize(self.db,self.engine,self.token,png)
            doc.src.verify()
            self.db.execute('INSERT OR REPLACE INTO regions VALUES(?,?,?,?,?)',
                            (*location,self.token,key))
            self.db.execute('DELETE FROM results WHERE NOT EXISTS '
                            '(SELECT 1 FROM regions WHERE regions.key=results.key)')
        lines = [dict(text=box[4],region=relative(box,crop)) for box in boxes]
        result = policy.batch(lines,options.offset,options.limit)
        if len(boxes)>=500 or any(len(b[4])==240 for b in boxes):
            result['warning'] = '识别结果可能被截断'
        return dict(result,state='ready' if boxes else 'no_text',page=no,source='ocr',
                    crop=crop,reused=reused)

    def matches(self, sha, page, terms):
        found = []
        state = 'not_indexed'
        where = ' AND '.join('instr(folded,?)>0' for _ in terms)
        rows = self.db.execute(f"""SELECT crop,engine,folded!='',{where},
                                  CASE WHEN {where} THEN boxes END
                                  FROM regions JOIN results USING(key)
                                  WHERE sha=? AND page=? ORDER BY crop""",(*terms,*terms,sha,page))
        for crop,engine,readable,hit,raw in rows:
            if engine!=self.token:
                if state=='not_indexed':
                    state='stale'
                continue
            if state!='indexed':
                state = 'indexed' if readable else 'no_text'
            if hit:
                boxes,bounds = json.loads(raw),json.loads(crop)
                region,excerpt = ocr.matched_region(boxes,bounds,terms)
                found.append(dict(source='ocr',page=page,snippet=excerpt,region=region,
                                  clip=ocr.context(boxes,bounds,region)))
        return state,found

