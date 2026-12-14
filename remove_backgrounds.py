"""Recursively remove image backgrounds; preserve originals and product paths."""
import argparse
import csv
import os
import shutil
import sys
from collections import Counter
from pathlib import Path
from uuid import uuid4

EXTENSIONS = {'.webp', '.png', '.jpg', '.jpeg', '.bmp', '.tif', '.tiff', '.avif', '.gif'}
MODEL = 'isnet-general-use'


def choose_folder():
    import tkinter as tk
    from tkinter import filedialog
    app = tk.Tk()
    app.withdraw()
    app.attributes('-topmost', True)
    try:
        return filedialog.askdirectory(title='Select the main image folder')
    finally:
        app.destroy()


def destination_for(relative):
    # Existing catalogue WebP and PNG names are retained exactly.
    return relative if relative.suffix.lower() in {'.webp', '.png'} else relative.with_suffix('.webp')


def save_atomic(image, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name('.' + target.name + '.' + uuid4().hex + '.tmp')
    try:
        if target.suffix.lower() == '.png':
            image.save(tmp, format='PNG', optimize=True)
        else:
            image.save(tmp, format='WEBP', quality=88, method=4, alpha_quality=100)
        from PIL import Image
        with Image.open(tmp) as check:
            check.load()
            if check.size != image.size or 'A' not in check.getbands():
                raise ValueError('Output failed dimension/transparency validation')
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)


def copy_atomic(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name('.' + target.name + '.' + uuid4().hex + '.tmp')
    try:
        shutil.copy2(source, tmp)
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)


def process(root, output, model=MODEL, dry_run=False):
    from PIL import Image, ImageOps
    paths = sorted((p for p in root.rglob('*') if p.is_file() and not p.is_symlink()
                    and p.suffix.lower() in EXTENSIONS), key=lambda p: str(p).casefold())
    # Allocate output names without clobbering two inputs with the same stem.
    used = set()
    jobs = []
    for src in sorted(paths, key=lambda p: (p.suffix.lower() not in {'.webp', '.png'}, str(p).casefold())):
        rel = src.relative_to(root)
        dst = destination_for(rel)
        if str(dst).casefold() in used:
            dst = dst.with_name(f'{dst.stem}_{src.suffix[1:].lower()}{dst.suffix}')
            n = 2
            while str(dst).casefold() in used:
                dst = dst.with_name(f'{destination_for(rel).stem}_{src.suffix[1:].lower()}_{n}{dst.suffix}')
                n += 1
        used.add(str(dst).casefold())
        jobs.append((src, output / dst))
    print(f'Input:  {root}\nOutput: {output}\nFound:  {len(jobs)} images', flush=True)
    if dry_run:
        for src, dst in jobs:
            print(f'{src.relative_to(root)} -> {dst.relative_to(output)}')
        return 0
    if not jobs:
        print('No supported image files found.')
        return 0
    output.mkdir(parents=True, exist_ok=True)
    session = None
    counts = Counter()
    report = output / 'background_removal_report.csv'
    with report.open('w', encoding='utf-8-sig', newline='') as log:
        writer = csv.writer(log)
        writer.writerow(['source', 'output', 'status', 'width', 'height', 'notes'])
        for i, (src, dst) in enumerate(jobs, 1):
            width = height = ''
            note = ''
            try:
                with Image.open(src) as raw:
                    if getattr(raw, 'n_frames', 1) != 1:
                        raise ValueError('Animated or multi-page image; not processed to avoid losing frames')
                    raw.load()
                    image = ImageOps.exif_transpose(raw).convert('RGBA')
                width, height = image.size
                alpha = image.getchannel('A')
                low, high = alpha.getextrema()
                if low == 0 and high == 0:
                    raise ValueError('Source image is completely transparent')
                if low < 255 and high > 0:
                    # Preserve existing transparency rather than segment it again.
                    if src.suffix.lower() in {'.webp', '.png'}:
                        copy_atomic(src, dst)
                    else:
                        save_atomic(image, dst)
                    status = 'ALREADY_TRANSPARENT'
                else:
                    if session is None:
                        print('Loading AI model (first run may download model weights)...', flush=True)
                        from rembg import new_session, remove
                        session = new_session(model, providers=['CPUExecutionProvider'])
                    result = remove(image.convert('RGB'), session=session).convert('RGBA')
                    mask = result.getchannel('A')
                    if mask.getextrema()[1] == 0:
                        raise ValueError('AI removed the entire image; no output written')
                    # Preserve original RGB pixels; use only the predicted alpha mask.
                    image.putalpha(mask)
                    save_atomic(image, dst)
                    histogram = mask.histogram()
                    removed = sum(histogram[:128]) / (width * height)
                    note = f'{removed:.1%} of pixels have alpha below 128'
                    status = 'REMOVED'
                    if removed < .001 or removed > .80:
                        status = 'REVIEW'
                        note += '; inspect foreground/background manually'
            except Exception as exc:
                status = 'FAILED'
                note = str(exc)
                if dst.exists():
                    note += '; an older output may still exist'
            counts[status] += 1
            writer.writerow([str(src.relative_to(root)), str(dst.relative_to(output)), status, width, height, note])
            log.flush()
            print(f'[{i}/{len(jobs)}] {status:20} {src.relative_to(root)}' + (f' -- {note}' if status in {'FAILED', 'REVIEW'} else ''), flush=True)
    print('\nSummary:', ', '.join(f'{k}: {v}' for k, v in sorted(counts.items())))
    print('Report:', report)
    print('Original folder was not modified. Review cover art before uploading.')
    return 1 if counts['FAILED'] else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', nargs='?', help='Main image folder (including subfolders)')
    parser.add_argument('--model', default=MODEL)
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()
    selected = args.folder or choose_folder()
    if not selected:
        print('No folder selected.')
        return 0
    root = Path(selected).expanduser().resolve()
    if not root.is_dir() or root == root.parent:
        parser.error('Select an existing folder, not the drive root.')
    output = root.with_name(root.name + '_no_background')
    if output.is_symlink() or output.resolve() == root or root in output.resolve().parents:
        parser.error('Unsafe output directory; please remove the output directory link.')
    return process(root, output, args.model, args.dry_run)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit('\nCancelled. Originals are unchanged.')
