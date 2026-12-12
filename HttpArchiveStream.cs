// HttpWebRequest supports the .NET Framework used by Windows PowerShell 5.1.
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Net;

namespace Novotent {
    // Seekable official ZIP reader. Downloads only blocks needed by ZipArchive.
    public sealed class HttpArchiveStream : Stream {
        private readonly Uri uri;
        private readonly long length;
        private readonly string etag;
        private long position;
        private const int BlockSize = 1024 * 1024;
        private readonly Dictionary<long, byte[]> cache = new Dictionary<long, byte[]>();
        private readonly Queue<long> order = new Queue<long>();

        public HttpArchiveStream(string url) : this(url, false) {}
        public HttpArchiveStream(string url, bool allowLoopbackForTests) {
            uri = new Uri(url);
            bool official = uri.Scheme == "https" && uri.Host == "get.enterprisedb.com" && uri.AbsolutePath.StartsWith("/postgresql/");
            bool test = allowLoopbackForTests && uri.Scheme == "http" && uri.IsLoopback;
            if ((!official && !test) || !String.IsNullOrEmpty(uri.UserInfo)) throw new ArgumentException("Expected official archive URL");
            for (int attempt = 0; ; attempt++) {
                HttpWebRequest request = (HttpWebRequest)WebRequest.Create(uri);
                request.Method = "HEAD"; request.Timeout = 30000;
                try {
                    using (HttpWebResponse response = (HttpWebResponse)request.GetResponse()) {
                        length = response.ContentLength; etag = response.Headers["ETag"];
                    }
                    break;
                } catch { if (attempt >= 2) throw; }
                finally { request.Abort(); }
            }
            if (length <= 0 || length > 1024L * 1024 * 1024) throw new IOException("Unexpected archive length");
        }

        private byte[] Block(long start) {
            byte[] existing;
            if (cache.TryGetValue(start, out existing)) return existing;
            long end = Math.Min(length - 1, start + BlockSize - 1);
            for (int attempt = 0; ; attempt++) {
                HttpWebRequest request = (HttpWebRequest)WebRequest.Create(uri);
                request.Timeout = 30000; request.ReadWriteTimeout = 60000;
                request.AddRange(start, end);
                if (!String.IsNullOrEmpty(etag)) request.Headers["If-Match"] = etag;
                try {
                    using (HttpWebResponse response = (HttpWebResponse)request.GetResponse()) {
                        string expected = String.Format(CultureInfo.InvariantCulture, "bytes {0}-{1}/{2}", start, end, length);
                        if (response.StatusCode != HttpStatusCode.PartialContent || response.Headers["Content-Range"] != expected)
                            throw new IOException("Invalid archive range response");
                        byte[] data = new byte[(int)(end - start + 1)];
                        using (Stream input = response.GetResponseStream()) {
                            int read = 0;
                            while (read < data.Length) {
                                int count = input.Read(data, read, data.Length - read);
                                if (count == 0) throw new EndOfStreamException("Truncated archive range");
                                read += count;
                            }
                            if (input.ReadByte() != -1) throw new IOException("Oversized archive range");
                        }
                        while (cache.Count >= 2) cache.Remove(order.Dequeue());
                        cache.Add(start, data); order.Enqueue(start); return data;
                    }
                } catch {
                    if (attempt >= 2) throw;
                } finally { request.Abort(); }
            }
        }

        public override int Read(byte[] buffer, int offset, int count) {
            if (buffer == null || offset < 0 || count < 0 || offset > buffer.Length - count) throw new ArgumentException();
            int total = 0;
            while (count > 0 && position < length) {
                long start = (position / BlockSize) * BlockSize;
                byte[] data = Block(start);
                int at = (int)(position - start);
                int amount = Math.Min(count, data.Length - at);
                Buffer.BlockCopy(data, at, buffer, offset, amount);
                position += amount; offset += amount; count -= amount; total += amount;
            }
            return total;
        }
        public override long Seek(long offset, SeekOrigin origin) {
            long next = origin == SeekOrigin.Begin ? offset : origin == SeekOrigin.Current ? position + offset : length + offset;
            if (next < 0) throw new IOException("Negative archive offset");
            position = next; return position;
        }
        public override bool CanRead { get { return true; } }
        public override bool CanSeek { get { return true; } }
        public override bool CanWrite { get { return false; } }
        public override long Length { get { return length; } }
        public override long Position { get { return position; } set { Seek(value, SeekOrigin.Begin); } }
        public override void Flush() {}
        public override void SetLength(long value) { throw new NotSupportedException(); }
        public override void Write(byte[] buffer, int offset, int count) { throw new NotSupportedException(); }
    }
}
