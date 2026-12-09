#
# Configuration deployment over netmiko: the per-read timeout of the configuration lines
#
import pathlib

import pytest
from box import Box

from netsim.cli.initial import netmiko as initial_netmiko
from netsim.data import get_box
from netsim.utils import netmiko as netmiko_utils

class FakeConnection:
  def __init__(self) -> None:
    self.kwargs: dict = {}

  def send_config_from_file(self, cfg_file: str, **kwargs) -> str:
    self.kwargs = kwargs
    return ''

  def set_base_prompt(self) -> None:                  # send_config sets the prompt after the initial configuration
    pass

@pytest.fixture
def no_commit(monkeypatch: pytest.MonkeyPatch) -> None:
  monkeypatch.setattr(netmiko_utils,'has_commit',lambda conn: False)   # The fake connection has no commit()

def send_initial(tmp_path: pathlib.Path, features: Box) -> dict:
  cfg_file = tmp_path / 'initial'
  cfg_file.write_text('hostname r1\n')
  conn = FakeConnection()
  initial_netmiko.send_config(conn,Box({'name':'r1'}),'initial',str(cfg_file),features,'')
  return conn.kwargs

def test_config_read_timeout_default(tmp_path: pathlib.Path, no_commit: None) -> None:
  kwargs = send_initial(tmp_path,Box({}))
  assert kwargs['read_timeout'] == 30                 # netmiko's default is 10 seconds: too short for a virtual device

def test_config_read_timeout_setting(tmp_path: pathlib.Path, no_commit: None) -> None:
  kwargs = send_initial(tmp_path,get_box({'netmiko':{'config':{'timeout':45}}}))
  assert kwargs['read_timeout'] == 45                 # The netmiko.config.timeout setting
