import asyncio
import errno
import logging
import signal
from signal import SIGTERM
import sys
import os
import time
import atexit

import psutil

logger = logging.getLogger('biliup')


def _is_live_biliup_pid(pid: int) -> bool:
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0 or not psutil.pid_exists(pid):
        return False
    try:
        proc = psutil.Process(pid)
        if not proc.is_running() or proc.status() == psutil.STATUS_ZOMBIE:
            return False
        proc_name = (proc.name() or '').lower()
        if 'biliup' in proc_name:
            return True
        cmdline = proc.cmdline() or []
        cmdline_str = ' '.join(str(arg) for arg in cmdline).lower()
        return 'biliup' in cmdline_str
    except psutil.NoSuchProcess:
        return False
    except psutil.AccessDenied:
        return True
    except psutil.Error:
        return False


# python模拟linux的守护进程
class Daemon(object):
    def __init__(self, pidfile, fn, change_currentdirectory=False, stdin='/dev/null', stdout='/dev/null',
                 stderr='/dev/null'):
        # 需要获取调试信息，改为stdin='/dev/stdin', stdout='/dev/stdout', stderr='/dev/stderr'，以root身份运行。
        self.stdin = stdin
        self.stdout = stdout
        self.stderr = stderr
        self.pidfile = pidfile
        self.fn = fn
        self.cd = change_currentdirectory

    def _daemonize(self):
        try:
            pid = os.fork()  # 第一次fork，生成子进程，脱离父进程
            if pid > 0:
                sys.exit(0)  # 退出主进程
        except OSError as e:
            sys.stderr.write('fork #1 failed: %d (%s)\n' % (e.errno, e.strerror))
            sys.exit(1)

        if self.cd:
            os.chdir("/")  # 修改工作目录
        os.setsid()  # 设置新的会话连接
        os.umask(0)  # 重新设置文件创建权限

        try:
            pid = os.fork()  # 第二次fork，禁止进程打开终端
            if pid > 0:
                sys.exit(0)
        except OSError as e:
            sys.stderr.write('fork #2 failed: %d (%s)\n' % (e.errno, e.strerror))
            sys.exit(1)

        # 重定向文件描述符
        sys.stdout.flush()
        sys.stderr.flush()
        # with open(self.stdin, 'r') as si, open(self.stdout, 'a+') as so, open(self.stderr, 'ab+', 0) as se:
        si = open(self.stdin, 'r')
        so = open(self.stdout, 'a+')
        se = open(self.stderr, 'ab+', 0)
        os.dup2(si.fileno(), sys.stdin.fileno())
        os.dup2(so.fileno(), sys.stdout.fileno())
        os.dup2(se.fileno(), sys.stderr.fileno())

        # 注册退出函数，根据文件pid判断是否存在进程
        atexit.register(self.delpid)
        pid = str(os.getpid())
        with open(self.pidfile, 'w+') as f:
            f.write('%s\n' % pid)
            # file(self.pidfile, 'w+').write('%s\n' % pid)

    def delpid(self):
        try:
            os.remove(self.pidfile)
        except FileNotFoundError:
            pass
        # logger.debug('进程结束')

    def start(self):
        # 检查pid文件是否存在以探测是否存在进程
        # logger.debug('准备启动进程')
        try:
            with open(self.pidfile, 'r') as pf:
                pid = int(pf.read().strip())
        except (IOError, ValueError):
            pid = None
            if os.path.exists(self.pidfile):
                self.delpid()

        if pid is not None:
            if _is_live_biliup_pid(pid):
                message = 'pidfile %s already exist. Daemon already running!\n'
                sys.stderr.write(message % self.pidfile)
                sys.exit(1)
            logger.warning(f'检测到陈旧或非 biliup 的 PID 文件 {self.pidfile} (pid={pid})，自动清理后继续启动')
            self.delpid()

        # 启动监控
        self._daemonize()
        self._run()

    def stop(self):
        # 从pid文件中获取pid
        try:
            with open(self.pidfile, 'r') as pf:
                pid = int(pf.read().strip())
        except (IOError, ValueError):
            pid = None

        if not pid or pid <= 0:  # 重启不报错
            if pid is not None and pid <= 0:
                self.delpid()
            message = 'pidfile %s does not exist. Daemon not running!\n'
            sys.stderr.write(message % self.pidfile)
            return

        if not _is_live_biliup_pid(pid):
            logger.warning(f'检测到陈旧或非 biliup 的 PID 文件 {self.pidfile} (pid={pid})，自动清理后退出')
            self.delpid()
            return

        # 杀进程
        deadline = time.monotonic() + 10.0
        try:
            while True:
                os.killpg(os.getpgid(pid), SIGTERM)
                if time.monotonic() >= deadline:
                    logger.warning(f'停止守护进程超时 (pid={pid})，尝试强制终止')
                    sigkill = getattr(signal, 'SIGKILL', None)
                    if sigkill is not None:
                        kill_esrch = False
                        try:
                            os.killpg(os.getpgid(pid), sigkill)
                        except OSError as kill_err:
                            if kill_err.errno != errno.ESRCH:
                                raise
                            kill_esrch = True
                        if not kill_esrch:
                            kill_deadline = time.monotonic() + 2.0
                            while time.monotonic() < kill_deadline:
                                try:
                                    os.kill(pid, 0)
                                except OSError as probe_err:
                                    if isinstance(probe_err, ProcessLookupError) or probe_err.errno == errno.ESRCH:
                                        break
                                if not _is_live_biliup_pid(pid):
                                    break
                                time.sleep(0.1)
                    self.delpid()
                    break
                time.sleep(0.1)
                # os.system('hadoop-daemon.sh stop datanode')
                # os.system('hadoop-daemon.sh stop tasktracker')
                # os.remove(self.pidfile)
        except OSError as err:
            if err.errno == errno.ESRCH:
                self.delpid()
            else:
                print(str(err))
                sys.exit(1)

    def restart(self):
        self.stop()
        self.start()

    def _run(self):
        """ run your fun"""
        asyncio.run(self.fn())
