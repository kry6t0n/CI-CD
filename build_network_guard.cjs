// Static snapshot builds have no reason to open TCP, TLS, UDP or DNS connections.
const net=require('net'),tls=require('tls'),dgram=require('dgram'),dns=require('dns');
function denied(){throw new Error('Network disabled for copied snapshot build');}
net.Socket.prototype.connect=denied;tls.connect=denied;
dgram.Socket.prototype.send=denied;dgram.Socket.prototype.connect=denied;
for(const name of Object.keys(dns)){
  if(name==='lookup'||name.startsWith('resolve')||name==='reverse')dns[name]=denied;
}
for(const name of Object.keys(dns.promises)){
  if(name==='lookup'||name.startsWith('resolve')||name==='reverse')dns.promises[name]=async()=>denied();
}
