"""Additional fixed queries with distractors, normalized spelling and multiple terms."""
import json
from pathlib import Path
import tempfile
from benchmark_search import invoke
from test_retrieval import textbook

CASES = [
    ('页表 TLB','TLB 快表与多级页表'),('DMA 周期','DMA 周期挪用'),
    ('ＲＴＴ 估计','RTT 估计与超时重传'),('磁盘 寻道','磁盘调度和寻道时间'),
    ('重定位','动态重定位'),('中断 向量','中断向量表'),
    ('地址 转换','逻辑地址向物理地址的转换'),('lru 缺页','LRU 的缺页次数'),
    ('分片 MTU','MTU 与 IP 分片'),('页框','物理内存页框分配'),
    ('FIFO','FIFO 队列'),('csma/cd','CSMA/CD 帧长度'),
]


def run():
    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp).resolve()
        target = folder/'模拟 资料.pdf'
        target.write_bytes(textbook(['窗口大小与页码']*36 + [line for _,line in CASES]))
        hit = 0
        for i,(keyword,_) in enumerate(CASES):
            result = invoke(folder/'work','file','search',str(target),keyword,'--pages','33-48')[0]
            assert len(result['matches'])<=5
            hit += any(m['page']==37+i for m in result['matches'])
        print(json.dumps({'top5':hit,'total':len(CASES)}))
        return hit/len(CASES)>=.90


if __name__=='__main__':
    raise SystemExit(0 if run() else 1)
