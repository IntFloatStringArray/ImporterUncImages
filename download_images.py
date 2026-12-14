"""ImporterUnc unified downloader: direct/product-page images, automatic white-padding cleanup, original WebP backups."""
import argparse, csv, io, posixpath, re, sys, time, zipfile
from pathlib import Path
from urllib.parse import urlparse, quote, urljoin
from html.parser import HTMLParser
import json, hashlib, os, shutil
from xml.etree import ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
import requests
from PIL import Image, ImageOps, ImageChops, ImageDraw

NS = {'s':'http://schemas.openxmlformats.org/spreadsheetml/2006/main', 'r':'http://schemas.openxmlformats.org/officeDocument/2006/relationships'}
MAX_BYTES = 25 * 1024 * 1024
Image.MAX_IMAGE_PIXELS = 40_000_000

def read_products(path, sheet):
    if path.suffix.lower() == '.csv':
        with path.open(encoding='utf-8-sig', newline='') as f:
            reader = csv.DictReader(f)
            rows = [{str(k).strip().lower(): (v or '').strip() for k,v in row.items() if k is not None} for row in reader]
        result = []
        seen = set()
        for row in rows:
            def get(*keys):
                return next((row[k] for k in keys if row.get(k)), '')
            pid, name, url, page = get('id','product id','product_id'), get('name','game','title'), get('image','image_url','image url'), get('source_page','source page','product_page')
            if not (pid or name or url or page): continue
            if not re.fullmatch(r'[A-Za-z0-9_-]+',pid) or pid.lower() in seen: raise ValueError(f'Invalid or duplicate product ID: {pid!r}')
            seen.add(pid.lower()); result.append((pid,name,url,page))
        return result
    with zipfile.ZipFile(path) as z:
        wb = ET.fromstring(z.read('xl/workbook.xml'))
        rels = {e.get('Id'):e.get('Target') for e in ET.fromstring(z.read('xl/_rels/workbook.xml.rels'))}
        sheets = wb.findall('s:sheets/s:sheet', NS)
        chosen = next((e for e in sheets if e.get('name').lower() == sheet.lower()), None)
        if chosen is None: raise ValueError(f'Sheet {sheet!r} not found. Available: {[e.get("name") for e in sheets]}')
        target = rels[chosen.get('{'+NS['r']+'}id')]
        target = target.lstrip('/') if target.startswith('/') else posixpath.normpath(posixpath.join('xl',target))
        strings = []
        if 'xl/sharedStrings.xml' in z.namelist():
            strings = [''.join(t.text or '' for t in e.findall('.//s:t',NS)) for e in ET.fromstring(z.read('xl/sharedStrings.xml'))]
        rows = []
        for row in ET.fromstring(z.read(target)).findall('.//s:sheetData/s:row', NS):
            cells = {}
            for c in row.findall('s:c',NS):
                col = re.match(r'[A-Z]+',c.get('r',''))
                if not col: continue
                v = c.find('s:v',NS); value = v.text or '' if v is not None else ''
                if c.get('t') == 's' and value: value = strings[int(value)]
                elif c.get('t') == 'inlineStr': value = ''.join(t.text or '' for t in c.findall('.//s:t',NS))
                cells[col.group()] = value.strip()
            rows.append(cells)
        if not rows: raise ValueError('Empty worksheet')
        headers = {v.lower().strip():k for k,v in rows[0].items()}
        def column(*names):
            for n in names:
                if n in headers: return headers[n]
            raise ValueError(f'Missing required column: {names}. Headers: {list(headers)}')
        idc, namec, urlc = column('id','product id','product_id'), column('name','game','title'), column('image','image_url','image url')
        pagec=next((headers[k] for k in ('source_page','source page','product_page') if k in headers),None)
        result=[]; seen=set()
        for r in rows[1:]:
            pid=r.get(idc,''); name=r.get(namec,''); url=r.get(urlc,'')
            if not (pid or name or url): continue
            if not pid or not re.fullmatch(r'[A-Za-z0-9_-]+',pid): raise ValueError(f'Invalid product ID: {pid!r} ({name})')
            if pid.lower() in seen: raise ValueError(f'Duplicate product ID: {pid}')
            seen.add(pid.lower()); result.append((pid,name,url,r.get(pagec,'')))
        return result

def check_file(path):
    with Image.open(path) as im:
        im.load(); return im.size

def fetch(url, referer=''):
    p=urlparse(url)
    if p.scheme not in ('http','https') or not p.netloc: raise ValueError('Not a direct HTTP(S) URL')
    headers={'User-Agent':'ImporterUncImageDownloader/2.0','Accept':'image/webp,image/jpeg,image/png,image/*;q=0.8'}
    if referer: headers['Referer']=referer
    for attempt in range(3):
        try:
            with requests.get(url,headers=headers,stream=True,timeout=(8,25),allow_redirects=True) as r:
                if r.status_code in (429,500,502,503,504) and attempt<2:
                    retry=r.headers.get('Retry-After',''); time.sleep(min(30,int(retry)) if retry.isdigit() else 2**attempt); continue
                r.raise_for_status()
                if 'text/html' in r.headers.get('Content-Type','').lower(): raise ValueError('HTML page, not an image')
                data=bytearray()
                for chunk in r.iter_content(65536):
                    data.extend(chunk)
                    if len(data)>MAX_BYTES: raise ValueError('Image exceeds 25 MB')
                return bytes(data)
        except (requests.ConnectionError,requests.Timeout):
            if attempt==2: raise
            time.sleep(2**attempt)
    raise RuntimeError('Retry limit reached')


class ProductImages(HTMLParser):
    def __init__(self):
        super().__init__()
        self.images=[]
        self.scripts=[]
        self.in_json=False
        self.buf=[]
    def handle_starttag(self, tag, attrs):
        a=dict(attrs)
        if tag=='meta' and (a.get('property','').lower() in ('og:image','og:image:secure_url') or a.get('name','').lower() in ('twitter:image','twitter:image:src')):
            if a.get('content'): self.images.append(a['content'])
        if tag=='script' and a.get('type','').lower()=='application/ld+json':
            self.in_json=True; self.buf=[]
    def handle_data(self, data):
        if self.in_json: self.buf.append(data)
    def handle_endtag(self, tag):
        if tag=='script' and self.in_json:
            self.in_json=False
            try: self.scripts.append(json.loads(''.join(self.buf)))
            except (ValueError,TypeError): pass

def product_images(obj):
    if isinstance(obj,list):
        for x in obj: yield from product_images(x)
    elif isinstance(obj,dict):
        t=obj.get('@type',[])
        if t=='Product' or isinstance(t,list) and 'Product' in t:
            v=obj.get('image',[])
            if not isinstance(v,list): v=[v]
            for x in v:
                if isinstance(x,str): yield x
                elif isinstance(x,dict):
                    for k in ('contentUrl','url'):
                        if isinstance(x.get(k),str): yield x[k]
        for k in ('@graph','mainEntity','itemListElement'):
            if k in obj: yield from product_images(obj[k])

def resolve_page(page):
    p=urlparse(page)
    if p.scheme not in ('http','https') or not p.netloc: raise ValueError('Invalid page URL')
    with requests.get(page,headers={'User-Agent':'ImporterUncImageDownloader/1.1','Accept':'text/html,application/xhtml+xml'},timeout=(8,25),stream=True) as r:
        r.raise_for_status()
        raw=bytearray()
        for chunk in r.iter_content(65536):
            raw.extend(chunk)
            if len(raw)>5*1024*1024: raise ValueError('Product page too large')
        parser=ProductImages()
        parser.feed(bytes(raw).decode(r.encoding or 'utf-8',errors='replace'))
        vals=[v for x in parser.scripts for v in product_images(x)]+parser.images
        return list(dict.fromkeys(urljoin(r.url,v) for v in vals if v and urlparse(urljoin(r.url,v)).scheme in ('http','https')))

def fetch_with_fallback(url,page):
    errors=[]
    if url:
        try:
            data=fetch(url,page)
            with Image.open(io.BytesIO(data)) as im:
                im.load()
                if min(im.size)<80: raise ValueError('Image too small')
            return data,url,False
        except Exception as e: errors.append(str(e))
    for source in dict.fromkeys(x for x in (page,url) if x):
        try:
            candidates=resolve_page(source)
            if not candidates: raise ValueError('No product image metadata found')
            for candidate in candidates[:5]:
                try:
                    data=fetch(candidate,source)
                    with Image.open(io.BytesIO(data)) as im:
                        im.load()
                        if min(im.size)<80: raise ValueError('Image too small')
                    return data,candidate,True
                except Exception as e: errors.append(str(e))
        except Exception as e: errors.append(str(e))
    raise ValueError('; '.join(errors)[:1000])

def digest(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest() if hasattr(hashlib, 'file_digest') else hashlib.sha256(f.read()).hexdigest()


def atomic_copy(source, target):
    tmp = target.with_name(target.name + '.tmp')
    try:
        shutil.copyfile(source, tmp)
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)


def save_webp(image, path):
    tmp = path.with_name(path.name + '.tmp')
    try:
        image.save(tmp, format='WEBP', lossless=True, method=4, exact=True)
        with Image.open(tmp) as check:
            check.load()
            if check.size != image.size or check.convert('RGBA').getchannel('A').tobytes() != image.getchannel('A').tobytes():
                raise ValueError('Output verification failed')
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def remove_background(im, threshold=248, mode='padding'):
    im = im.convert('RGBA')
    w, h = im.size
    if im.getchannel('A').getextrema()[0] < 255:
        return im, 0, 'ALREADY_TRANSPARENT', 'Existing transparency preserved.'
    # A pixel is eligible only when every RGB channel is near white.
    r, g, b, a = im.split()
    white = ImageChops.darker(ImageChops.darker(r, g), b).point(lambda n: 255 if n >= threshold else 0)
    foreground = ImageChops.invert(white)
    bounds = foreground.getbbox()
    if bounds is None:
        return im, 0, 'REVIEW', 'Entire image is near white; no changes.'
    x0, y0, x1, y1 = bounds
    if mode == 'padding':
        # Never remove any pixel inside the detected artwork rectangle.
        # Require visible evidence of a product/foreground edge on each
        # padded side to avoid deleting white strips of a full-bleed cover.
        margin = max(3, round(min(w,h)*0.008))
        mask = Image.new('L', (w,h), 0)
        draw = ImageDraw.Draw(mask)
        if x0 >= margin: draw.rectangle((0,0,x0-1,h-1),fill=255)
        if w-x1 >= margin: draw.rectangle((x1,0,w-1,h-1),fill=255)
        if y0 >= margin: draw.rectangle((0,0,w-1,y0-1),fill=255)
        if h-y1 >= margin: draw.rectangle((0,y1,w-1,h-1),fill=255)
        # Require padding on opposing sides for more confidence.
        if not ((x0>=margin and w-x1>=margin) or (y0>=margin and h-y1>=margin)):
            return im,0,'REVIEW','No clear opposing white margins; kept original.'
        mask = ImageChops.multiply(mask, white)
    else:
        # Only white pixels connected to the outside; never globally erase white.
        padded = Image.new('L', (w+2,h+2), 255)
        padded.paste(white,(1,1))
        ImageDraw.floodfill(padded, (0,0), 128, thresh=0)
        mask = padded.crop((1,1,w+1,h+1)).point(lambda n:255 if n==128 else 0)
    removed = mask.histogram()[255]
    frac = removed / (w*h)
    if not removed:
        return im,0,'UNCHANGED','No eligible outer white background.'
    if frac > 0.60:
        return im,0,'REVIEW','Would remove over 60% of canvas; kept original.'
    im.putalpha(ImageChops.invert(mask))
    return im,removed,'PROCESSED', 'Review edges before publishing.' if mode=='connected' else 'Outer padding removed; artwork rectangle preserved.'



def process_new_image(im, dest):
    """Prepare both files before replacing either; original is pre-cleanup WebP."""
    original=dest.with_name(dest.stem+'-og.webp')
    dest.parent.mkdir(parents=True,exist_ok=True)
    stage_original=original.with_name(original.name+'.new')
    stage_output=dest.with_name(dest.name+'.new')
    try:
        # Retain the downloader's existing WebP encoding, without background edits.
        im.save(stage_original,format='WEBP',quality=88,method=4)
        with Image.open(stage_original) as raw:
            raw.load(); out,n,status,note=remove_background(raw)
        if n: save_webp(out,stage_output)
        else: atomic_copy(stage_original,stage_output)
        check_file(stage_original); check_file(stage_output)
        os.replace(stage_original,original)
        os.replace(stage_output,dest)
        return status,n,note
    finally:
        stage_original.unlink(missing_ok=True); stage_output.unlink(missing_ok=True)


def cleanup_existing(dest, prior, legacy_state):
    original=dest.with_name(dest.stem+'-og.webp')
    current=digest(dest)
    if original.exists():
        oh=digest(original)
        known=(prior.get('background_original_sha256')==oh and prior.get('background_output_sha256')==current)
        legacy=(legacy_state.get('original')==oh and legacy_state.get('output')==current)
        if known and prior.get('background_status') not in ('','FAILED','REVIEW',None):
            return prior['background_status'],prior.get('background_removed_percent',''),prior.get('background_notes',''),oh,current
        if not (known or legacy or current==oh):
            return 'REVIEW','','Original backup differs and provenance is unknown; left both files unchanged. Use --force with source workbook to refresh.','',''
    else:
        atomic_copy(dest,original)
    with Image.open(original) as raw:
        raw.load(); out,n,status,note=remove_background(raw)
    if n: save_webp(out,dest)
    elif digest(dest)!=digest(original): atomic_copy(original,dest)
    return status,round(100*n/(out.width*out.height),2),note,digest(original),digest(dest)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workbook',type=Path,nargs='?')
    parser.add_argument('--cleanup-only',action='store_true',help='Clean existing -1.webp files without network downloads; workbook optional')
    parser.add_argument('--sheet',default='Products')
    parser.add_argument('--output',type=Path,default=Path('images'))
    parser.add_argument('--report',type=Path,default=Path('image_download_report.csv'))
    parser.add_argument('--base-url',default='',help='Optional public URL prefix corresponding to --output')
    parser.add_argument('--workers',type=int,default=2)
    parser.add_argument('--force',action='store_true',help='Re-download previously successful files')
    parser.add_argument('--dry-run',action='store_true',help='Check workbook rows, no downloading')
    args=parser.parse_args()
    if not args.workbook and not args.cleanup_only: parser.error('Supply a workbook/CSV or use --cleanup-only')
    if args.cleanup_only and args.force: parser.error('--force requires a normal download run')
    old={}
    if args.report.exists():
        with args.report.open(encoding='utf-8-sig',newline='') as f:
            old={r['product_id']:r for r in csv.DictReader(f) if r.get('product_id')}
    legacy_state={}
    state_path=args.output/'.background_state.json'
    if state_path.exists():
        try: legacy_state=json.loads(state_path.read_text(encoding='utf-8'))
        except (OSError,ValueError): print('Warning: old cleanup state unreadable; ambiguous backups will be preserved.')
    if args.workbook:
        products=read_products(args.workbook,args.sheet)
    else:
        products=[]
        for dest in sorted(args.output.glob('*/*-1.webp')):
            pid=dest.parent.name
            if dest.name!=f'{pid}-1.webp' or not re.fullmatch(r'[A-Za-z0-9_-]+',pid): continue
            prior=old.get(pid,{})
            products.append((pid,prior.get('game',pid),prior.get('source_url',''),prior.get('source_page','')))
    print(f'Loaded {len(products)} products; {sum(bool(r[2]) for r in products)} have image URLs.')
    if args.dry_run: return
    def run(item):
        pid,name,url,page=item; rel=f'{pid}/{pid}-1.webp'; dest=args.output/rel
        original=dest.with_name(dest.stem+'-og.webp')
        prior=old.get(pid,{})
        record=dict(product_id=pid,game=name,source_url=url,source_page=page,resolved_image_url='',status='',width='',height='',local_file='',hosted_url_candidate='',notes='',original_file='',background_status='',background_removed_percent='',background_notes='',background_original_sha256='',background_output_sha256='')
        try:
            if args.cleanup_only:
                if not dest.is_file(): raise ValueError('Local image missing; no download attempted in cleanup-only mode')
                status=prior.get('status') or 'LOCAL_ONLY'
                for key in ('source_url','source_page','resolved_image_url','notes','hosted_url_candidate'):
                    if key in prior: record[key]=prior[key]
            else:
                if not (url or page): raise ValueError('Missing image URL; source research required')
                status=''
                if not args.force and dest.is_file() and prior.get('source_url')==url and prior.get('source_page','')==page and prior.get('status') in ('DOWNLOADED','CACHED','LOW_RESOLUTION'):
                    try:
                        check_file(dest); status='CACHED'; record['resolved_image_url']=prior.get('resolved_image_url',''); record['notes']=prior.get('notes','')
                    except Exception: status=''
            if not status:
                data,resolved,from_page=fetch_with_fallback(url,page)
                if from_page: record['notes']='Extracted from product page; verify exact cover and edition.'
                record['resolved_image_url']=resolved
                with Image.open(io.BytesIO(data)) as raw:
                    if raw.width*raw.height>40_000_000: raise ValueError('Image exceeds pixel limit')
                    raw.load(); im=ImageOps.exif_transpose(raw); w,h=im.size
                    if min(w,h)<80: raise ValueError(f'Likely thumbnail or placeholder ({w}x{h})')
                    im.thumbnail((1200,1200), Image.Resampling.LANCZOS)
                    im=im.convert('RGBA' if 'A' in im.getbands() or 'transparency' in im.info else 'RGB')
                    bg,n,note=process_new_image(im,dest)
                    pct=round(100*n/(im.width*im.height),2); oh=digest(original); dh=digest(dest)
                status='DOWNLOADED'
            else:
                try:
                    bg,pct,note,oh,dh=cleanup_existing(dest,prior,legacy_state.get(rel,{}))
                except Exception as ex:
                    bg,pct,note,oh,dh='FAILED','',str(ex),'',''
            record.update(original_file=str(original) if original.exists() else '',background_status=bg,background_removed_percent=pct,background_notes=note,background_original_sha256=oh,background_output_sha256=dh)
            w,h=check_file(dest)
            if h<600 and status!='FAILED':
                status='LOW_RESOLUTION'
                warning='Below preferred 600px height; manually review.'
                if warning not in record['notes']: record['notes']=(record['notes']+' '+warning).strip()
            record.update(status=status,width=w,height=h,local_file=str(dest))
            if args.base_url: record['hosted_url_candidate']=args.base_url.rstrip('/')+'/'+quote(rel,safe='/')
        except Exception as ex:
            record['status']='FAILED'; record['notes']=str(ex)
            # Preserve previous backup provenance if a replacement download fails.
            for key in ('original_file','background_status','background_removed_percent','background_notes','background_original_sha256','background_output_sha256'):
                record[key]=prior.get(key,'')
        print(f"{record['status']:15} {record['background_status']:20} {name}",flush=True)
        return record
    with ThreadPoolExecutor(max_workers=max(1,min(args.workers,4))) as pool: records=list(pool.map(run,products))
    args.report.parent.mkdir(parents=True,exist_ok=True)
    fields=['product_id','game','source_url','source_page','resolved_image_url','status','width','height','local_file','hosted_url_candidate','notes','original_file','background_status','background_removed_percent','background_notes','background_original_sha256','background_output_sha256']
    tmp=args.report.with_suffix('.tmp')
    with tmp.open('w',encoding='utf-8-sig',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=fields,extrasaction='ignore'); writer.writeheader()
        merged={**old, **{r['product_id']:r for r in records}}
        writer.writerows(merged.values())
    tmp.replace(args.report)
    from collections import Counter
    print('\nSummary:',dict(Counter(r['status'] for r in records)))
    print('Background cleanup:',dict(Counter(r['background_status'] for r in records))); print('Report:',args.report.resolve()); print('Images:',args.output.resolve())
    print('Manually verify the exact game, region, edition, image rights and any watermark before publishing.')
if __name__=='__main__':
    try: main()
    except Exception as exc: sys.exit(f'ERROR: {exc}')
