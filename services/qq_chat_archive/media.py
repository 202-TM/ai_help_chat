"""Copy image bytes into a content-addressed archive; retain failures for retry."""
import asyncio
import hashlib
import ipaddress
import json
import os
import re
import shutil
import socket
import tempfile
import time
from pathlib import Path
from urllib.parse import unquote, urlsplit

import aiohttp
from PIL import Image

from model import dumps
from store import Store

Image.MAX_IMAGE_PIXELS = 120_000_000


def local_path(value):
    value = str(value or '').replace('::NTOSFull::','')
    if value.startswith('file://'):
        value = unquote(urlsplit(value).path).lstrip('/')
    return Path(value) if value and not value.startswith(('http://','https://','base64://')) else None


def image_md5(metadata):
    value=str(metadata.get('md5') or '').lower()
    if re.fullmatch(r'[0-9a-f]{32}',value):return value
    name=Path(str(metadata.get('file') or metadata.get('file_id') or '')).stem.lower()
    return name if re.fullmatch(r'[0-9a-f]{32}',name) else ''


class Media:
    def __init__(self, root, db_path, config):
        self.root = Path(root).resolve()
        self.db_path = db_path
        self.config = config
        self.roots = [Path(p).resolve() for p in config['media_roots']]
        self.max_bytes = config.get('max_image_bytes',64*1024*1024)

    def index(self):
        store = Store(self.db_path)
        count=0
        try:
            for root in self.roots:
                if not root.is_dir(): continue
                for folder,dirs,files in os.walk(root):
                    dirs[:] = [d for d in dirs if not Path(folder,d).is_symlink()]
                    for name in files:
                        if Path(name).suffix.lower() not in ('.jpg','.jpeg','.png','.gif','.webp','.bmp','.avif','.heic','.tif','.tiff'): continue
                        p = Path(folder,name)
                        if not self.allowed(p): continue
                        variant = 'thumbnail' if any(x.lower() in ('thumb','thumbs','thumbnail','chatthumb') for x in p.parts) else 'cache'
                        store.db.execute('INSERT OR REPLACE INTO cache_files VALUES(?,?,?)',(name.lower(),str(p),variant))
                        count+=1
                        if count%1000==0:
                            store.set_state('cache_index',{'files':count,'state':'running'})
                            store.commit()
            store.set_state('cache_index',{'files':count,'state':'complete','at':time.time()})
            store.commit()
            return count
        finally:store.close()

    def allowed(self, path):
        if not path.is_absolute() or not any(path.is_relative_to(root) for root in self.roots):
            return False
        resolved = path.resolve()
        return any(resolved.is_relative_to(root) for root in self.roots)

    def candidates(self, metadata):
        out=[]
        for key in ('path','local_path','file','file_id','file_path'):
            p=local_path(metadata.get(key))
            if p and self.allowed(p):out.append((p,'cache'))
        names=set()
        md5=image_md5(metadata)
        for key in ('file','file_id','name'):
            name=Path(str(metadata.get(key) or '')).name.lower()
            if name and not name.startswith(('http:','https:')): names.add(name)
        if md5:
            names.update(md5+ext for ext in ('.png','.jpg','.jpeg','.gif','.webp','.bmp','.avif'))
        store=Store(self.db_path, read_only=True)
        try:
            for name in names:
                for r in store.db.execute('SELECT path,variant FROM cache_files WHERE name=?',(name,)):
                    out.append((Path(r[0]),r[1]))
        finally:store.close()
        seen=set()
        for p,variant in sorted(out,key=lambda x:x[1]=='thumbnail'):
            if str(p) not in seen and p.is_file() and self.allowed(p):
                seen.add(str(p));yield p,variant

    def preserve(self, source, metadata, variant='received'):
        """Verify image type, preserve exact bytes, then atomically publish by SHA256."""
        if source.stat().st_size>self.max_bytes:raise ValueError('image_exceeds_size_limit')
        if shutil.disk_usage(self.root).free<max(self.max_bytes*2,1024**3):raise OSError('archive_disk_space_low')
        with Image.open(source) as im:
            width,height=im.size
            fmt=im.format
            im.verify()
        ext={'JPEG':'.jpg','PNG':'.png','GIF':'.gif','WEBP':'.webp','BMP':'.bmp','AVIF':'.avif','TIFF':'.tiff'}.get(fmt)
        if not ext:raise ValueError('unsupported_image_format')
        folder=self.root/'data'/'images'
        folder.mkdir(parents=True,exist_ok=True)
        fd,tmp=tempfile.mkstemp(prefix='.copy-',dir=folder)
        sha=hashlib.sha256();md5=hashlib.md5();size=0
        try:
            with os.fdopen(fd,'wb') as dst,source.open('rb') as src:
                for chunk in iter(lambda:src.read(1024*1024),b''):
                    size+=len(chunk)
                    if size>self.max_bytes:raise ValueError('image_exceeds_size_limit')
                    dst.write(chunk);sha.update(chunk);md5.update(chunk)
                dst.flush();os.fsync(dst.fileno())
            hexdigest=sha.hexdigest()
            target=folder/hexdigest[:2]/(hexdigest+ext)
            target.parent.mkdir(parents=True,exist_ok=True)
            with Image.open(tmp) as copied:
                copied.verify()
            if not target.exists():os.replace(tmp,target)
            expected=image_md5(metadata)
            if expected:
                variant='original' if md5.hexdigest()==expected else 'preview'
            return {'sha256':hexdigest,'relative_path':target.relative_to(self.root).as_posix(),
                    'size':size,'width':width,'height':height,'variant':variant}
        finally:
            Path(tmp).unlink(missing_ok=True)

    def copy_cached(self, metadata):
        expected=image_md5(metadata)
        if expected:
            store=Store(self.db_path, read_only=True)
            try:
                r=store.db.execute('SELECT metadata FROM image_objects WHERE md5=?',(expected,)).fetchone()
                if r:
                    result=json.loads(r[0])
                    if (self.root/result['relative_path']).is_file():return result
            finally:store.close()
        best=None
        for path,variant in self.candidates(metadata):
            try:result=self.preserve(path,metadata,variant)
            except (OSError,ValueError,Image.DecompressionBombError):continue
            if result['variant']!='preview':
                if expected and result['variant']=='original':
                    store=Store(self.db_path, initialize=False)
                    try:
                        store.db.execute('INSERT OR REPLACE INTO image_objects VALUES(?,?)',(expected,dumps(result)));store.commit()
                    finally:store.close()
                return result
            if best is None or result['width']*result['height']>best['width']*best['height']:best=result
        return best

    async def validate_url(self, url):
        p=urlsplit(url)
        host=(p.hostname or '').lower()
        suffixes=('qq.com','qq.com.cn','qpic.cn','qqmail.com')
        if p.scheme not in ('http','https') or p.username or p.password or not any(host==s or host.endswith('.'+s) for s in suffixes):
            raise ValueError('unapproved_image_host')
        if p.port not in (None,80,443):raise ValueError('unapproved_image_port')
        addresses=await asyncio.get_running_loop().getaddrinfo(host,p.port or (443 if p.scheme=='https' else 80),type=socket.SOCK_STREAM)
        for address in addresses:
            ip=ipaddress.ip_address(address[4][0])
            fakeip=self.config.get('allow_fakeip_dns',False) and ip.version==4 and ip in ipaddress.ip_network('198.18.0.0/15')
            if not ip.is_global and not fakeip:raise ValueError('non_public_image_address')

    async def download(self, session, url, metadata):
        for _ in range(4):
            await self.validate_url(url)
            async with session.get(url,allow_redirects=False,timeout=aiohttp.ClientTimeout(total=35)) as response:
                if response.status in (301,302,303,307,308):
                    from urllib.parse import urljoin
                    url=urljoin(url,response.headers.get('Location',''));continue
                if response.status!=200:raise ValueError('image_http_'+str(response.status))
                if response.content_length and response.content_length>self.max_bytes:raise ValueError('image_exceeds_size_limit')
                folder=self.root/'data'/'downloads';folder.mkdir(parents=True,exist_ok=True)
                fd,tmp=tempfile.mkstemp(prefix='.download-',dir=folder)
                try:
                    size=0
                    with os.fdopen(fd,'wb') as f:
                        async for chunk in response.content.iter_chunked(256*1024):
                            size+=len(chunk)
                            if size>self.max_bytes:raise ValueError('image_exceeds_size_limit')
                            f.write(chunk)
                    return await asyncio.to_thread(self.preserve,Path(tmp),metadata,'received')
                finally:Path(tmp).unlink(missing_ok=True)
        raise ValueError('image_redirect_limit')

    async def fetch(self, session, metadata, rpc=None, historical=False):
        cached=await asyncio.to_thread(self.copy_cached,metadata)
        if cached and cached['variant'] not in ('thumbnail','preview'):return cached
        if historical:return cached
        urls=[metadata.get(k) for k in ('url','original_url','preview_url','thumb_url')]
        last_error=None
        for url in urls:
            if not isinstance(url,str) or not url.startswith(('http://','https://')):continue
            try:return await self.download(session,url,metadata)
            except (aiohttp.ClientError,TimeoutError,ValueError,OSError) as e:last_error=type(e).__name__
        if rpc and metadata.get('file'):
            try:
                info=await rpc('get_image',{'file':str(metadata['file'])})
                merged={**metadata,**{k:v for k,v in info.items() if v}}
                result=await asyncio.to_thread(self.copy_cached,merged)
                if result:return result
                url=info.get('url') or info.get('file')
                if isinstance(url,str) and url.startswith(('http://','https://')):return await self.download(session,url,merged)
            except (RuntimeError,TimeoutError,aiohttp.ClientError,ValueError,OSError):last_error='image_refresh_failed'
        if cached:return cached
        if last_error:raise RuntimeError(last_error)
        return None
