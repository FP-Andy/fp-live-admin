"""Courtside workbench bundle for a staff laptop (FHL), pinned by content hash.

The laptop runs this same workbench (``serve.py`` + the static screens) on its
own loopback, so the code it runs must be exactly the deployed Courtside
release: case files it backs up to the server are read by that release.
The Courtside worker publishes the bundle into the shared store at start-up,
like the GPU worker-code tar; the FPC API only serves the published file.

No media, credentials, user data, models or runtime configuration are bundled.
"""
import gzip,hashlib,io,json,os,re,tarfile
from pathlib import Path,PurePosixPath
from job_store import atomic,now

ROOT=Path(__file__).resolve().parents[2]
STORE=ROOT/'runtime/kbl-cv/workbench'
SCHEMA='courtside-workbench-bundle/v1'
APP='apps/web/public/kbl-grayzone'
# Private or legacy paths under the web root (see its .gitignore).
APP_PRIVATE=('frames/','posters/','review-survey/','assets/poses/','assets/report-fonts/','data/')
APP_LEGACY={'index.html','case.html','case.mjs'}
SCRIPT_SUFFIXES={'.py','.mjs','.json','.md','.cpp','.png'}
REPORT_ASSETS='assets/courtside-report'
NAME=re.compile(r'^[A-Za-z0-9_][A-Za-z0-9_. -]*$')

def _report_assets():
    configured=os.environ.get('COURTSIDE_REPORT_ASSETS')
    path=Path(configured) if configured else ROOT/REPORT_ASSETS
    return path if path.is_dir() else None

def files():
    """(bundle path, source file) pairs, sorted. Tests and private data excluded."""
    rows=[]
    scripts=ROOT/'scripts/kbl_grayzone'
    for path in scripts.rglob('*'):
        if not path.is_file() or path.is_symlink() or '__pycache__' in path.parts:continue
        rel=path.relative_to(scripts)
        if rel.name.startswith('test_') or path.suffix not in SCRIPT_SUFFIXES:continue
        if len(rel.parts)>2 or (len(rel.parts)==2 and rel.parts[0]!='video-assets'):continue
        rows.append((f'scripts/kbl_grayzone/{rel.as_posix()}',path))
    for name in ('fpa_cv_bytetrack.py','fpa_cv_uniforms.py'):
        if (ROOT/'scripts'/name).is_file():rows.append((f'scripts/{name}',ROOT/'scripts'/name))
    app=ROOT/APP
    for path in app.rglob('*'):
        if not path.is_file() or path.is_symlink():continue
        rel=path.relative_to(app).as_posix()
        if rel in APP_LEGACY or rel.startswith(APP_PRIVATE) or rel.split('/')[-1].startswith('.'):continue
        rows.append((f'{APP}/{rel}',path))
    report=_report_assets()
    for path in (report.iterdir() if report else ()):
        if path.is_file() and not path.is_symlink() and not path.name.startswith('.'):
            rows.append((f'{REPORT_ASSETS}/{path.name}',path))
    for rel,_ in rows:
        parts=PurePosixPath(rel).parts
        if any(p in ('','.','..') or not NAME.fullmatch(p) for p in parts):raise ValueError(f'묶음에 넣을 수 없는 이름: {rel}')
    return sorted(rows)

def content_digest(rows):
    """Identity of the bundle: path\\0sha256 per file (independent of tar metadata)."""
    digest=hashlib.sha256()
    for rel,path in rows:digest.update(rel.encode()+b'\0'+hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()

def build(rows):
    """Reproducible tar.gz: fixed order, mtime, owner and mode."""
    raw=io.BytesIO()
    with tarfile.open(fileobj=raw,mode='w',format=tarfile.PAX_FORMAT) as tar:
        for rel,path in rows:
            data=path.read_bytes();info=tarfile.TarInfo(rel)
            info.size=len(data);info.mtime=0;info.mode=0o644;info.uid=info.gid=0;info.uname=info.gname=''
            tar.addfile(info,io.BytesIO(data))
    out=io.BytesIO()
    with gzip.GzipFile(fileobj=out,mode='wb',mtime=0,compresslevel=6) as gz:gz.write(raw.getvalue())
    return out.getvalue()

def publish():
    """Write ``<sha>.tar.gz`` and ``current.json`` once per release (idempotent)."""
    rows=files();sha=content_digest(rows)
    STORE.mkdir(parents=True,exist_ok=True)
    archive=STORE/f'{sha}.tar.gz'
    if not archive.is_file():
        data=build(rows);tmp=archive.with_name(f'.{archive.name}.{os.getpid()}.tmp')
        tmp.write_bytes(data);os.chmod(tmp,0o644);tmp.replace(archive)
    data=archive.read_bytes()
    current={'schema':SCHEMA,'sha256':sha,'archiveSha256':hashlib.sha256(data).hexdigest(),'size':len(data),
             'files':len(rows),'publishedAt':now()}
    old=read_current()
    if not old or any(old.get(k)!=current[k] for k in ('sha256','archiveSha256','size')):atomic(STORE/'current.json',current)
    else:current=old
    # Keep the previous few bundles for laptops still mid-download.
    for stale in sorted(STORE.glob('*.tar.gz'),key=lambda p:p.stat().st_mtime)[:-4]:
        if stale!=archive:stale.unlink(missing_ok=True)
    return current

def read_current():
    try:value=json.loads((STORE/'current.json').read_text())
    except (OSError,ValueError):return None
    return value if isinstance(value,dict) and value.get('schema')==SCHEMA else None

def verify_tree(root,expected):
    """Laptop side: recompute the content digest of an unpacked bundle."""
    root=Path(root);digest=hashlib.sha256()
    for rel in sorted(expected):
        digest.update(rel.encode()+b'\0'+hashlib.sha256((root/rel).read_bytes()).digest())
    return digest.hexdigest()

if __name__=='__main__':print(json.dumps(publish(),ensure_ascii=False))
