"""Stable local Linux OFD locks. Closing the parent never unlocks a child FD."""
from contextlib import contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
import stat
from uuid import UUID
from app import control_plane
try:
    import fcntl
except ImportError:
    fcntl = None

class LockBusy(RuntimeError): pass
class LockUnsafe(RuntimeError): pass
_fds = ContextVar('producer_fds', default=())

_DEFAULT_ROOT = '/var/lib/video-summary-app/deletion-control'

def root():
    return control_plane.control_root(default=_DEFAULT_ROOT, create=True, error_cls=LockUnsafe, error_message='CONTROL_UNSAFE')

def runtime():
    return control_plane.runtime_dir(default=_DEFAULT_ROOT, create=True, error_cls=LockUnsafe, error_message='CONTROL_UNSAFE')

def name(identifier):
    value=str(identifier)
    if value.startswith('import-'):return 'import-'+str(UUID(value[7:]))
    return str(UUID(value))

def inherited_fds():return _fds.get()

@contextmanager
def _hold(key, shared=False):
    if fcntl is None:raise LockUnsafe('LINUX_LOCKS_REQUIRED')
    directory=root()/'locks'
    if directory.is_symlink():raise LockUnsafe('CONTROL_UNSAFE')
    directory.mkdir(exist_ok=True,mode=0o700)
    path=directory/(key+'.lock');anchor=directory/(key+'.anchor')
    fd=os.open(path,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    token=None
    try:
        try:os.link(path,anchor,follow_symlinks=False)
        except FileExistsError:pass
        def valid():
            a=os.lstat(anchor);p=os.lstat(path);f=os.fstat(fd)
            if not all(stat.S_ISREG(x.st_mode) for x in (a,p,f)) or len({(x.st_dev,x.st_ino) for x in (a,p,f)})!=1:
                raise LockUnsafe('LOCK_INODE_CHANGED')
        valid()
        try:fcntl.flock(fd,(fcntl.LOCK_SH if shared else fcntl.LOCK_EX)|fcntl.LOCK_NB)
        except BlockingIOError:raise LockBusy('PRODUCER_BUSY') from None
        valid()
        if shared:token=_fds.set(_fds.get()+(fd,))
        yield fd
        valid()
    finally:
        if token is not None:_fds.reset(token)
        os.close(fd) # Never LOCK_UN: children may still share the same OFD.

def producer(task_id):return _hold(name(task_id),True)
def exclusive(task_id):return _hold(name(task_id))
def cleanup_global():return _hold('cleanup-global')

def producer_ready():
    try:
        from app.deletion_control import identity_ready
        directory=control_plane.runtime_dir(default=_DEFAULT_ROOT, error_cls=LockUnsafe, error_message='CONTROL_UNSAFE')
        identity=control_plane.read_json_nosymlink(directory.parent/'identity.json', error_cls=LockUnsafe, error_message='CONTROL_UNSAFE')
        ready=control_plane.read_json_nosymlink(directory/'producer-ready', error_cls=LockUnsafe, error_message='CONTROL_UNSAFE')
        return identity_ready() and ready=={'deployment_id':identity['deployment_id']}
    except Exception:return False
