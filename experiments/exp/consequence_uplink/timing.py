"""Transport experiments with independent encoders and one serial GCC decoder."""

from collections import defaultdict
from heapq import heappop, heappush
from time import perf_counter_ns

from .wire import NAMES, PERIOD, PROPAGATION, TTL, frame, received


def measured(call,*args):
    start=perf_counter_ns()
    result=call(*args)
    return result,perf_counter_ns()-start


class TimedChannel:
    def __init__(self,codec,inject,clock=PROPAGATION):
        self.codec=codec
        self.inject=inject
        self.clock=clock
        self.last_tick=None
        self.enc_free=dict.fromkeys(NAMES,0)
        self.dec_free=0
        self.to_decode=[]
        self.to_deliver=[]
        self.last={}
        self.serial=0
        self.events=[]
        self.samples=defaultdict(list)

    def push(self,queue,when,item):
        self.serial+=1
        heappush(queue,(when,self.serial,item))

    def send_and_advance(self,now,reports):
        if self.last_tick is not None and now-self.last_tick != PERIOD:
            raise ValueError("Expected a constant 20 ms physical report period")
        self.last_tick=now
        for domain in NAMES:
            payload, encode_ns=measured(self.codec.encoder.encode,domain,reports[domain])
            start=max(now,self.enc_free[domain])
            done=start+(encode_ns if self.inject else 0)
            self.enc_free[domain]=done
            arrival=done+self.clock[domain]
            wire=frame(self.codec,domain,now,payload,arrival)
            self.push(self.to_decode,arrival,wire)
            self.samples["encode_"+domain].append(encode_ns)
            self.events.append(dict(type="tx",domain=domain,source_ns=now, encode_start_ns=start,
                                    transport_start_ns=done, transport_ns=self.clock[domain],
                                    transport_arrival_ns=arrival,valid_until_ns=now+TTL,bits=wire.bits,
                                    encode_wall_ns=encode_ns))

        while self.to_decode and self.to_decode[0][0] <= now:
            arrival,_,wire=heappop(self.to_decode)
            start=max(arrival,self.dec_free)
            item, decode_ns=measured(received,self.codec,wire)
            done=start+(decode_ns if self.inject else 0)
            self.dec_free=done
            item["arrival_ns"]=done
            self.push(self.to_deliver,done,(wire.domain,item))
            self.samples["decode_"+wire.domain].append(decode_ns)
            self.events.append(dict(type="rx_scheduled",domain=wire.domain,source_ns=wire.source_ns,
                                    decode_start_ns=start,arrival_ns=done,decode_wall_ns=decode_ns,
                                    crosses_one_step=done>wire.source_ns+PERIOD,expired_on_arrival=done>=wire.valid_until_ns))
        while self.to_deliver and self.to_deliver[0][0] <= now:
            _,_,(domain,item)=heappop(self.to_deliver)
            if domain not in self.last or item["source_ns"] > self.last[domain]["source_ns"]:
                self.last[domain]=item
        return self.last

    def take_events(self):
        result=self.events
        self.events=[]
        return result
