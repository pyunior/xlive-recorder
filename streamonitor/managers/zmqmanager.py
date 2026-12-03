import zmq
from streamonitor.manager import Manager
import streamonitor.log as log


class ZMQManager(Manager):
    def __init__(self, streamers):
        super().__init__(streamers)
        self.logger = log.Logger("manager_zmq")

    def run(self):
        with zmq.Context.instance().socket(zmq.REP) as socket:
            # LINGER=0 o el proceso no puede salir: pyzmq registra un atexit
            # que destruye el contexto, y eso espera indefinidamente a que se
            # cierren los sockets abiertos. Este vive en un hilo daemon
            # bloqueado en recv_string(), asi que nunca se cierra solo: el
            # 2026-12-03 el proceso imprimio "Shutdown complete" y se quedo
            # colgado 10 min hasta que systemd lo mato con SIGKILL.
            socket.setsockopt(zmq.LINGER, 0)
            # Solo loopback: este socket acepta comandos de control sin
            # ninguna autenticación. Con "tcp://*" quedaba expuesto a internet.
            # Para controlarlo de forma remota, túnel SSH:
            #   ssh -L 6969:127.0.0.1:6969 <host>
            socket.bind("tcp://127.0.0.1:6969")
            while True:
                line = socket.recv_string()
                self.logger.info("[ZMQ] " + line)
                reply = self.execCmd(line)
                if type(reply) is str:
                    socket.send_string(reply)
                else:
                    socket.send_string('')
