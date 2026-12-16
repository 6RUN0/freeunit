// Command regex-load measures HTTP keep-alive requests over a private Unix socket.
package main

import (
	"bufio"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"os"
	"sort"
	"sync"
	"sync/atomic"
	"time"
)

func main() {
	socket := flag.String("socket", "", "local listener")
	path := flag.String("path", "/", "encoded request path")
	status := flag.Int("status", 200, "required HTTP status")
	bodyBytes := flag.Int64("body-bytes", 0, "required body bytes per response, -1 accepts any")
	connection := flag.String("connection", "keepalive", "required connection state: keepalive, close, any")
	count := flag.Int("count", 16000, "requests")
	rate := flag.Int("rate", 0, "aggregate requests per second, zero for saturation")
	flag.Parse()
	const clients = 16
	if *count < clients || *rate < 0 || (*connection != "keepalive" && *connection != "close" && *connection != "any") {
		log.Fatal("invalid request count or rate")
	}
	request := []byte(fmt.Sprintf("GET %s HTTP/1.1\r\nHost: localhost\r\n\r\n", *path))
	durations := make([]time.Duration, *count)
	var ready, done sync.WaitGroup
	var closed, receivedBodyBytes atomic.Int64
	ready.Add(clients)
	done.Add(clients)
	start := make(chan struct{})
	var epoch time.Time
	for client := 0; client < clients; client++ {
		go func(offset int) {
			defer done.Done()
			var conn net.Conn
			var reader *bufio.Reader
			dial := func() {
				var err error
				conn, err = net.DialTimeout("unix", *socket, time.Second)
				if err != nil {
					log.Fatal(err)
				}
				reader = bufio.NewReader(conn)
			}
			dial()
			defer func() {
				if conn != nil {
					conn.Close()
				}
			}()
			ready.Done()
			<-start
			for i := offset; i < *count; i += clients {
				if conn == nil {
					dial()
				}
				begin := time.Now()
				if *rate > 0 {
					// Include scheduling delay rather than hiding stalled requests.
					begin = epoch.Add(time.Duration(i) * time.Second / time.Duration(*rate))
					time.Sleep(time.Until(begin))
				}
				if _, err := conn.Write(request); err != nil {
					log.Fatal(err)
				}
				resp, err := http.ReadResponse(reader, nil)
				if err != nil {
					log.Fatal(err)
				}
				n, err := io.Copy(io.Discard, resp.Body)
				resp.Body.Close()
				if err != nil || (*bodyBytes >= 0 && n != *bodyBytes) || resp.StatusCode != *status {
					log.Fatalf("unexpected response: %s (%d bytes, %v)", resp.Status, n, err)
				}
				receivedBodyBytes.Add(n)
				if (*connection == "keepalive" && resp.Close) || (*connection == "close" && !resp.Close) {
					log.Fatalf("unexpected connection state: close=%t", resp.Close)
				}
				if resp.Close {
					closed.Add(1)
					conn.Close()
					conn = nil
					reader = nil
				}
				durations[i] = time.Since(begin)
			}
		}(client)
	}
	ready.Wait()
	epoch = time.Now()
	close(start)
	done.Wait()
	elapsed := time.Since(epoch)
	sort.Slice(durations, func(i, j int) bool { return durations[i] < durations[j] })
	result := map[string]float64{
		"body_bytes": float64(receivedBodyBytes.Load()) / float64(*count),
		"closed":     float64(closed.Load()),
		"rps":        float64(*count) / elapsed.Seconds(),
	}
	for _, p := range []int{50, 95, 99} {
		result[fmt.Sprintf("p%d_us", p)] = float64(durations[(*count*p+99)/100-1]) / 1000
	}
	if err := json.NewEncoder(os.Stdout).Encode(result); err != nil {
		log.Fatal(err)
	}
}
