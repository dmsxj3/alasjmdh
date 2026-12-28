import os
from datetime import datetime
from queue import Full
from typing import NamedTuple

from cached_property import cached_property
from module.logger import logger
from module.config.deep import deep_get


class ResourceSample(NamedTuple):
    pid: int
    group: str
    amount: int
    when: datetime
    source: str
    estimated: bool


class LogRes:
    """
    set attr--->
    Logres(AzurLaneConfig).<res_name>=resource_value:int
    OR  ={'Value:int, 'Limit/Total':int}:dict
    """
    # Set only in a WebUI worker. No sockets or files for standalone tasks.
    _queue = None
    _instance = None

    @classmethod
    def bind_worker(cls, config_name, queue):
        cls._instance = config_name
        cls._queue = queue

    def __init__(self, config, source=None, reader=None):
        self.__dict__.update(config=config, source=source, valid=getattr(reader, 'first_result_valid', True),
                             sampled_at=datetime.now().replace(microsecond=0))

    def _publish(self, group, amount, estimated):
        if self._queue is None or not self.source or getattr(self.config, 'config_name', None) != self._instance:
            return
        try:
            self._queue.put_nowait(ResourceSample(os.getpid(), group, int(amount),
                                                   self.sampled_at, self.source, estimated))
        except (OSError, EOFError, Full, ValueError, TypeError):
            # Losing the GUI must not interrupt a task or trigger another config write.
            pass

    def __setattr__(self, key, value):
        self.record(key, value)

    def record(self, key, value, estimated=False):
        if self.valid is False:
            return
        if key in self.groups:
            _key_group = f'Dashboard.{key}'
            original = deep_get(self.config.data, keys=_key_group)
            if isinstance(value, int):
                value = {'Value': value}
            if isinstance(value, dict):
                for value_name, _value in value.items():
                    _key = _key_group + f'.{value_name}'
                    # Multiple samples may arrive before config.update().
                    if _value == self.config.modified.get(_key, original[value_name]):
                        continue
                    self.config.modified[_key] = _value
                    _key_time = _key_group + f'.Record'
                    _time = datetime.now().replace(microsecond=0)
                    self.config.modified[_key_time] = _time
                # Same value: refresh the observation in memory, leave Record and disk alone.
                if 'Value' in value:
                    self._publish(key, value['Value'], estimated)
        else:
            logger.info('No such resource on dashboard')
            super().__setattr__(key, value)

    @cached_property
    def groups(self) -> dict:
        from module.config.utils import read_file, filepath_argument
        return deep_get(d=read_file(filepath_argument("dashboard")), keys='Dashboard')

    """
    def log_res(self, name, modified: dict, update=True):
        if name in self.groups:
            key = f'Dashboard.{name}'
            original = deep_get(self.config.data, keys=key)
            _mod = False
            for value_name, value in modified.items():
                if value == original[value_name]:
                    continue
                _key = key + f'.{value_name}'
                self.config.modified[_key] = value
                _mod = True
            if _mod:
                _key_time = key + f'.Record'
                _time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                self.config.modified[_key_time] = _time
                if update:
                    self.config.update()
        else:
            logger.warning('No such resource!')
        return True
        """
