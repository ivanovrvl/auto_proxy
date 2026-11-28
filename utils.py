import os
import sys
import time
import requests
import json
from threading import Event, Thread, Lock
import psutil
from datetime import datetime

def dt2str(dt):
    if isinstance(dt, (int, float)):
        dt = datetime.fromtimestamp(dt)
    return str(dt) if dt else None

class Listener:

    def __init__(self, event:Event):
        super().__init__()
        self.event = event
        self.signaled = True

class Signaler:

    def __init__(self):
        super().__init__()
        self.listeners:[Listener] = []

    def signal(self):
        try:
            while True:
                o:Listener = self.listeners.pop()
                o.signaled = True
                if o.event:
                    o.event.set()
        except IndexError:
            pass

    def add_listener(self, li:Listener):
        self.listeners.append(li)

class BaseProcess:
    pass

class BaseProcess:

    def __init__(self):
        super().__init__()
        self._event = Event()
        self._thread = Thread(target=self.__process_internal__)
        self._thread.setDaemon(True)
        self._listeners = []
        self.__next_start__ = None
        self.__signaled__ = True
        self.__last_error__ = None
        self.__last_error_at__ = None
        self.sleep_on_error = 60
        self._iddle_timeout = 60 # или None
        #self.__started_from__ = None
        self.__last_start__ = None
        self.__is_started__ = None
        self.__last_heartbeat__ = None

    def _on_error(self, e:Exception):
        print(str(e))
        if self.sleep_on_error > 0:
            time.sleep(self.sleep_on_error)

    def get_last_heartbeat(self):
        return self.__last_heartbeat__

    def get_started_from(self):
        return self.__started_from__

    def heartbeat(self):
        self.__last_heartbeat__ = time.time()

    def _process(self):
        pass

    def schedule_at(self, t:float):
        if self.__next_start__ is None or self.__next_start__ > t:
            self.__next_start__ = t

    def reached(self, t:float):
        if t and t > time.time():
            self.schedule_at(t)
            return False
        return True

    def schedule_delay(self, delay:float)->float:
        t = time.time() + delay
        self.schedule_at(t)
        return t

    def _process_internal(self):
        self._process()

    def __process_internal__(self):
        while True:
            if not self.__signaled__ and not self._event.is_set():
                if self.__next_start__ is None:
                    self._event.wait(timeout=self._iddle_timeout)
                else:
                    timeout = self.__next_start__ - time.time()
                    if timeout > 0:
                        self._event.wait(timeout=timeout)
            self.__signaled__ = True
            self._event.clear()
            try:
                self.__next_start__ = None
                self.__last_start__ = time.time()
                self.__is_started__ = True
                self._process_internal()
                self.__is_started__ = False
                self.__signaled__ = False
            except Exception as e:
                self.__is_started__ = False
                self.__last_error__ = e
                self.__last_error_at__ = time.time()
                self._on_error(e)

    def start(self):
        self._thread.start()

    def join(self, timeout=None):
        self._thread.join(timeout=timeout)

    def get_last_error(self):
        return self.__last_error__

    def get_last_at(self):
        return self.__last_error_at__

    def signal(self):
        self._event.set()

    def add_listener(self, listener:Event):
        self._listeners.append(listener)

    def remove_listener(self, listener:Event):
        self._listeners.remove(listener)

    def notify_listeners(self):
        for o in self._listeners:
            o.set()

    def subscribe(self, process:BaseProcess):
        process.add_listener(self._event)

    def unsubscribe(self, process:BaseProcess):
        process.remove_listener(self._event)

    def get_status(self)->dict:
        return {
            "signaled": self.__signaled__,
            "started": self.__is_started__,
            "last_start": dt2str(self.__last_start__),
            "next_start": dt2str(self.__next_start__),
            "last_error": str(self.get_last_error()),
        }

class Watchdog(BaseProcess):

    def __init__(self, observable:BaseProcess, check_interval:float, timeout:float):
        super().__init__()
        self.observable = observable
        self.timeout = timeout
        self.check_interval = check_interval
        self.__next_check__ = None

    def _process(self):
        if self.reached(self.__next_check__):
            self.__next_check__ = self.schedule_delay(self.check_interval)
            t = self.observable.get_started_from()
            if t is not None:
                h = self.observable.get_last_heartbeat()
                if h is not None and h > t:
                    t = h
                if self.reached(t + self.timeout):
                    print("Watchdog timeout detected")
                    self._on_timeout()

    def _on_timeout(self):
        parent = psutil.Process(os.getpid())
        for child in parent.children(recursive=True):
            child.kill()

class ProcessKiller(BaseProcess):

    def __init__(self):
        super().__init__()
        self._kill = False

    def _process(self):
        if self._kill:
            self.schedule_delay(1)
            parent = psutil.Process(os.getpid())
            for child in parent.children(recursive=True):
                child.kill()
            parent.kill()
            #sys.exit(130)

    def kill(self):
        if not self._kill:
            self._kill = True
            self.signal()

    def is_killing(self) -> bool:
        return self._kill

    def check(self):
        if self._kill:
            raise Exception("Killing")

def download_if_modified(url, file_name:str, metafile_name:str, timeout=30, proxies=None):
    """
    Скачивает файл по URL и сохраняет в local_path, используя условные запросы HTTP.
    Если файл уже существует и не изменился на сервере, скачивание не выполняется.
    """
    # Проверяем существование основного файла
    headers = {}

    # Если файл существует, пытаемся загрузить метаданные для условного запроса
    if os.path.exists(metafile_name):
        try:
            with open(metafile_name, 'r') as f:
                meta = json.load(f)
            if 'last_modified' in meta:
                headers['If-Modified-Since'] = meta['last_modified']
            if 'etag' in meta:
                headers['If-None-Match'] = meta['etag']
        except (json.JSONDecodeError, IOError):
            # Если метафайл поврежден, игнорируем его
            pass

    # Выполняем GET-запрос с потоковой передачей
    response = requests.get(url, headers=headers, stream=True, timeout=timeout, proxies=proxies)
    response.raise_for_status()

    # Обработка ответа
    if response.status_code == 304:
        return False
    elif response.status_code == 200:
        # Создаем директорию для файла, если необходимо
        os.makedirs(os.path.dirname(os.path.abspath(metafile_name)), exist_ok=True)
        # Сохраняем содержимое
        with open(file_name, 'wb') as f:
            for chunk in response.iter_content(chunk_size=8192):
                if chunk:
                    f.write(chunk)
        # Сохраняем метаданные
        meta = {}
        if 'Last-Modified' in response.headers:
            meta['last_modified'] = response.headers['Last-Modified']
        if 'ETag' in response.headers:
            meta['etag'] = response.headers['ETag']
        with open(metafile_name, 'w') as f:
            json.dump(meta, f)
        return True
    else:
        print(f"Unexpected status code: {response.status_code} {response.reason}")


if __name__ == '__main__':

    if False:
        file_name = 'WHITE-CIDR-RU-all.txt'
        url = f'https://raw.githubusercontent.com/igareck/vpn-configs-for-russia/refs/heads/main/{file_name}'

        print( download_if_modified(url, file_name) )


    else:

        class Test(BaseProcess):

            def __init__(self):
                super().__init__()
                self._next = None
                self._next2 = None

            def _process(self):

                if self.reached(self._next):
                    print(time.time())
                    self._next = self.schedule_delay(3)

                if self.reached(self._next2):
                    print(time.time())
                    self._next2 = self.schedule_delay(5)



        t = Test()
        t.start()

        t.join(20)
