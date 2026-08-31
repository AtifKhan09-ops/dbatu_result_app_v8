#!/usr/bin/env python3
from __future__ import annotations
import argparse, json, re
from pathlib import Path
from typing import Any, Optional
import pdfplumber

SUBJECT_X = [139.0,220.5,302.0,383.5,465.0,546.5,628.0,709.5,791.0,872.5,954.0,1035.5]
PRN_RE = re.compile(r'^\d{14,16}$')
STATUS_RE = re.compile(r'^(PASS|FAIL|WITHHELD|CANCEL)$', re.I)
GRADE_RE = re.compile(r'^(?P<gp>\d+(?:\.\d+)?)/(?P<grade>[A-Z]{2})/(?P<wgp>\d+(?:\.\d+)?)(?:\((?P<remark>[^)]+)\))?$', re.I)

def nearest_subject(x: float, centers: list[float] | None=None, tolerance: float=16.0) -> Optional[int]:
    c=centers or SUBJECT_X
    d,i=min((abs(x-v),j) for j,v in enumerate(c))
    return i if d<=tolerance else None

def words_at_y(words,target,tol=1.5): return [w for w in words if abs(w['top']-target)<=tol]

def value_by_subject(words,target,centers=None,tol=1.5):
    out={}
    for w in words_at_y(words,target,tol):
        idx=nearest_subject((float(w['x0'])+float(w['x1']))/2,centers)
        if idx is not None: out[idx]=w['text']
    return out

def number_value(text):
    if text is None:return None
    t=str(text).strip().strip('()').strip()
    if t.upper() in {'AU','AOO','ZOO','--','—','-','AB'}: return None
    try:return float(t)
    except ValueError:return None

def grade_value(text):
    if not text:return {'grade_point':None,'grade':None,'weighted_grade_point':None,'remark':None,'raw':None}
    t=str(text).strip()
    if t.upper()=='AU':return {'grade_point':None,'grade':'AU','weighted_grade_point':None,'remark':None,'raw':t}
    m=GRADE_RE.match(t)
    if not m:return {'grade_point':None,'grade':None,'weighted_grade_point':None,'remark':None,'raw':t}
    return {'grade_point':float(m.group('gp')),'grade':m.group('grade').upper(),'weighted_grade_point':float(m.group('wgp')),'remark':m.group('remark'),'raw':t}

def parse_subject_header(page):
    text=page.crop((0,45,page.width,110)).extract_text(x_tolerance=1,y_tolerance=2) or ''
    text=text.split('Seat No.',1)[0]
    pat=re.compile(r'(24[A-Z0-9]+)\s*:\s*(.*?)(?=\s+24[A-Z0-9]+\s*:|$)',re.S)
    out=[]
    for m in pat.finditer(text):
        code=m.group(1); desc=' '.join(m.group(2).split())
        cm=re.search(r'\s*\(Credit\s*:\s*(\d+(?:\.\d+)?)\s*\)\s*$',desc)
        credit=None
        if cm:
            credit=float(cm.group(1)); credit=int(credit) if credit.is_integer() else credit
            name=desc[:cm.start()].strip()
        else:name=desc
        out.append({'code':code,'name':name,'credit':credit})
    return out

def detect_centers(page, n):
    # This DBATU template has fixed 81.5-point spacing. The subject header
    # occupies the first n positions even when one subject is omitted.
    return SUBJECT_X[:n]

def header_layout(page, centers, n):
    words=page.extract_words(x_tolerance=1,y_tolerance=2)
    ese_y=[]
    for w in words:
        if w['text'].upper()=='ESE' and 160<w['top']<205:
            if all(abs(w['top']-y)>2 for y in ese_y): ese_y.append(w['top'])
    ese_y.sort()
    has_int=any(w['text'].upper()=='INT' and 225<w['top']<245 for w in words)
    # Map each subject to its ESE row and maximum from the actual header.
    ese_type=[None]*n
    for r,y in enumerate(ese_y):
        for w in words_at_y(words,y,1.5):
            m=re.match(r'^(\d+)\/(?:\d+)$',w['text'])
            if not m: continue
            idx=nearest_subject((float(w['x0'])+float(w['x1']))/2,centers)
            if idx is not None and idx<n:
                ese_type[idx]=(r, int(m.group(1)))
    # Student block geometry is determined by whether INT TOTAL exists and
    # whether the header has one or two ESE rows.
    if has_int:
        offsets={'ese':[10.7,29.3],'ca':47.9,'mid':66.5,'int':85.1,'total':103.7,'grade':123.8}
    elif len(ese_y)>=2:
        offsets={'ese':[10.7,29.3],'ca':47.9,'mid':66.5,'int':None,'total':85.1,'grade':105.2}
    else:
        offsets={'ese':[10.7],'ca':29.3,'mid':47.9,'int':None,'total':66.5,'grade':86.6}
    return offsets, ese_type

def parse_student(page, words, prn_word, subjects, centers, layout):
    base=prn_word['top']; same=words_at_y(words,base,1.5)
    # Parse status from the same student header line. Some statuses are at far right.
    status=next((w['text'].upper() for w in same if STATUS_RE.match(w['text'])),None)
    # If status sits a fraction of a point away, inspect the immediate header band.
    if status is None:
        band=[w for w in words if abs(w['top']-base)<=1.8]
        status=next((w['text'].upper() for w in band if STATUS_RE.match(w['text'])),None)
    name=''; gender=None; institute=None; seat_no=None
    sorted_same=sorted(same,key=lambda w:w['x0'])
    pi=next((i for i,w in enumerate(sorted_same) if PRN_RE.match(w['text'])),None)
    if pi is not None:
        # Status can be elsewhere on same line, so stop before 5-digit code rather than status.
        rest=sorted_same[pi+1:]
        si=next((i for i,w in enumerate(rest) if re.fullmatch(r'\d{5}',w['text'])),None)
        if si is not None:
            nt=[w['text'] for w in rest[:si]]
            if nt and nt[0].startswith('(F)'): gender='F'; nt[0]=nt[0][3:]
            elif nt and nt[0].startswith('(M)'): gender='M'; nt[0]=nt[0][3:]
            name=' '.join(t for t in nt if t)
            after=rest[si:]; seat_no=after[0]['text'] if after else None
            di=next((i for i,w in enumerate(after) if w['text']=='-'),None)
            if di is not None: institute=' '.join(w['text'] for w in after[di+1:])
    offs,ese_type=layout
    def row(off): return value_by_subject(words,base+off,centers,1.5) if off is not None else {}
    ese_rows=[row(o) for o in offs['ese']]
    ca=row(offs['ca']); mid=row(offs['mid']); intr=row(offs['int']); total=row(offs['total']); grade=row(offs['grade'])
    # Some rows can drift slightly in supplementary output. If a row is empty,
    # try +/- 1.2 points without changing the selected row order.
    def tolerant(off, current):
        if current or off is None:return current
        best=current
        for d in (-1.2,-0.8,0.8,1.2):
            v=value_by_subject(words,base+off+d,centers,0.8)
            if len(v)>len(best):best=v
        return best
    ca=tolerant(offs['ca'],ca); mid=tolerant(offs['mid'],mid); intr=tolerant(offs['int'],intr); total=tolerant(offs['total'],total); grade=tolerant(offs['grade'],grade)
    ese_rows=[tolerant(o,v) for o,v in zip(offs['ese'],ese_rows)]
    student_subjects=[]
    for i,sub in enumerate(subjects):
        ese=None; ese_max=None
        typ=ese_type[i] if i<len(ese_type) else None
        if typ is not None:
            r,mx=typ; ese_max=mx
            if r<len(ese_rows): ese=number_value(ese_rows[r].get(i))
        else:
            # fallback: find a numeric ESE value in any ESE row
            for r,v in enumerate(ese_rows):
                x=number_value(v.get(i))
                if x is not None: ese=x; ese_max=40 if r==1 else 60; break
        ca_v=number_value(ca.get(i)); mid_v=number_value(mid.get(i)); int_v=number_value(intr.get(i)); total_v=number_value(total.get(i)); gr=grade_value(grade.get(i))
        comps=[v for v in (ese,ca_v,mid_v,int_v) if v is not None]
        calc=sum(comps) if comps else None
        match=None
        if total_v is not None and all(v is not None for v in (ese,ca_v,mid_v,int_v)): match=abs(total_v-calc)<1e-6
        student_subjects.append({'code':sub['code'],'name':sub['name'],'credit':sub['credit'],'marks':{'ese':ese,'ese_max':ese_max,'ca_internal':ca_v,'mid_internal':mid_v,'internal_total':int_v,'total':total_v},'grade':gr,'validation':{'calculated_total':calc,'total_matches_components':match}})
    # Summary is to the right. SGPA is only printed for PASS; failed/withheld
    # records still have grade-point total, credits and total marks.
    sgpa=gp_total=credit_total=total_marks=None
    for w in words:
        dt=w['top']-base; x=w['x0']
        if abs(dt-13.2)<=2 and 1350<=x<=1450: sgpa=number_value(w['text'])
        elif abs(dt-27.6)<=2 and 1350<=x<=1450: gp_total=number_value(w['text'])
        elif abs(dt-27.6)<=2 and 1500<=x<=1570: credit_total=number_value(w['text'])
        elif abs(dt-41.9)<=2 and 1500<=x<=1580: total_marks=number_value(w['text'])
    # Ensure PASS SGPA is captured even if x drifts a little.
    if sgpa is None and status=='PASS':
        for w in words:
            if abs((w['top']-base)-13.2)<=2.0 and 1300<=w['x0']<=1500:
                v=number_value(w['text'])
                if v is not None: sgpa=v; break
    weighted=sum(s['grade']['weighted_grade_point'] for s in student_subjects if s['grade']['weighted_grade_point'] is not None)
    credits=sum(s['credit'] or 0 for s in student_subjects if s['grade']['grade'] not in {None,'AU','FF'} and s['marks']['total'] is not None)
    return {'prn':prn_word['text'],'name':name,'gender':gender,'seat_no':seat_no,'institute':institute,'result':status,'sgpa':sgpa,'total_grade_points':gp_total,'credits_reported':credit_total,'total_marks':total_marks,'derived':{'weighted_grade_points_sum':round(weighted,2),'earned_credits_from_numeric_subjects':credits,'subject_total_validation_failures':sum(1 for s in student_subjects if s['validation']['total_matches_components'] is False)},'subjects':student_subjects}

def parse_pdf(pdf_path):
    with pdfplumber.open(str(pdf_path)) as pdf:
        if not pdf.pages: raise ValueError('PDF has no pages')
        first=pdf.pages[0]; subjects=parse_subject_header(first)
        if not subjects: raise ValueError('No subject definitions were found in the DBATU PDF header')
        centers=detect_centers(first,len(subjects)); layout=header_layout(first,centers,len(subjects))
        words=first.extract_words(x_tolerance=1,y_tolerance=2)
        # credits from header
        cw=next((w for w in words if w['text'].upper()=='CREDIT'),None)
        if cw:
            vals=value_by_subject(words,cw['top'],centers,1.5)
            for i in range(len(subjects)):
                v=number_value(vals.get(i))
                if v is not None: subjects[i]['credit']=int(v) if v.is_integer() else v
        # metadata
        text=first.extract_text(x_tolerance=1,y_tolerance=2) or ''
        m=re.search(r'EXAMINATION\s*:\s*Bachelor of Technology \((.*?)\)\s+SEMESTER\s*-\s*(\d+)\s+([^\n]+?)\s*\(\s*([^)]*)\)',text,re.I)
        exam={'university':'Dr. Babasaheb Ambedkar Technological University'}
        if m: exam.update({'program':f'Bachelor of Technology ({m.group(1)})','semester':int(m.group(2)),'session':m.group(3).strip(),'exam_type':m.group(4).strip()})
        students=[]; counts=[]
        for page_no,page in enumerate(pdf.pages,1):
            ws=page.extract_words(x_tolerance=1,y_tolerance=2); prns=[w for w in ws if PRN_RE.match(w['text'])]
            counts.append(len(prns))
            for prn in prns:
                s=parse_student(page,ws,prn,subjects,centers,layout); s['source_page']=page_no; students.append(s)
        if not students: raise ValueError('No PRNs found')
        return {'parser':{'name':'dbatu-result-parser','template':'DBATU Institute Record','version':'0.3.0-dynamic-layout'},'exam':exam,'subjects':subjects,'summary':{'pages':len(pdf.pages),'students':len(students),'students_per_page':counts},'students':students}

def main():
    ap=argparse.ArgumentParser(); ap.add_argument('pdf'); ap.add_argument('-o','--output',default='results.json'); a=ap.parse_args(); d=parse_pdf(a.pdf); Path(a.output).write_text(json.dumps(d,indent=2,ensure_ascii=False),encoding='utf-8'); print(f"Parsed {d['summary']['students']} students from {d['summary']['pages']} pages"); print(f"Subjects: {len(d['subjects'])}"); print(f"Wrote: {a.output}"); print('Subject-total validation failures:',sum(s['derived']['subject_total_validation_failures'] for s in d['students']))
if __name__=='__main__':main()
