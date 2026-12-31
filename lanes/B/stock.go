// Offline oracle only. This program is never linked into the Blood package.
package main

import (
	"bytes"
	"context"
	"encoding/binary"
	"encoding/json"
	"fmt"
	"io"
	apps "k8s.io/api/apps/v1"
	core "k8s.io/api/core/v1"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	meta "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/runtime"
	"k8s.io/apimachinery/pkg/runtime/serializer"
	"k8s.io/apimachinery/pkg/runtime/serializer/protobuf"
	"k8s.io/client-go/rest"
	"net/http"
	"os"
)

func must(err error) {
	if err != nil {
		panic(err)
	}
}
func check(ok bool) {
	if !ok {
		panic("unexpected wire object")
	}
}
func read(path string) []byte { b, err := os.ReadFile(path); must(err); return b }
func main() {
	s := runtime.NewScheme()
	must(core.AddToScheme(s))
	must(apps.AddToScheme(s))
	codecs := serializer.NewCodecFactory(s)
	decode := func(b []byte) runtime.Object {
		o, _, err := codecs.UniversalDeserializer().Decode(b, nil, nil)
		must(err)
		return o
	}
	if os.Args[1] == "prepare" {
		p := &core.Pod{TypeMeta: meta.TypeMeta{Kind: "Pod", APIVersion: "v1"}, ObjectMeta: meta.ObjectMeta{Name: "p", Namespace: "ns", Labels: map[string]string{"app": "demo"}}}
		b, err := json.Marshal(p)
		must(err)
		must(os.WriteFile("pod.json", b, 0600))
		return
	}
	for _, ext := range []string{".json", ".pb"} {
		p := decode(read("created" + ext)).(*core.Pod)
		check(p.Namespace == "ns" && p.ResourceVersion == "1" && p.Name == "p" && p.Labels["app"] == "demo")
		list := decode(read("list" + ext)).(*core.PodList)
		check(list.ResourceVersion == "2" && len(list.Items) == 1 && list.Items[0].Spec.NodeName == "n1")
		for _, name := range []string{"conflict", "expired"} {
			st := decode(read(name + ext)).(*meta.Status)
			check((name == "conflict" && st.Code == 409 && st.Reason == "Conflict") || (name == "expired" && st.Code == 410 && st.Reason == "Expired"))
		}
		d := decode(read("deployment" + ext)).(*apps.Deployment)
		check(*d.Spec.Replicas == 130 && d.Status.ReadyReplicas == 3)
		data := bytes.NewReader(read("watch" + ext))
		dec := json.NewDecoder(data)
		for _, typ := range []string{"MODIFIED", "DELETED"} {
			var event meta.WatchEvent
			if ext == ".pb" {
				var size uint32
				must(binary.Read(data, binary.BigEndian, &size))
				check(int(size) <= data.Len())
				b := make([]byte, size)
				_, err := data.Read(b)
				must(err)
				_, _, err = protobuf.NewRawSerializer(s, s).Decode(b, nil, &event)
				must(err)
			} else {
				must(dec.Decode(&event))
			}
			obj := decode(event.Object.Raw).(*core.Pod)
			check(event.Type == typ && obj.Status.Phase == "Running" && obj.Spec.NodeName == "n1")
		}
		check(data.Len() == 0 && (ext == ".pb" || !dec.More()))
		replay(codecs, ext)
		fmt.Println("stock 0.37.3", ext, "create list conflict expired deployment watch OK")
	}
}

// A transport fixture, with no sockets. Exercise client-go's stream negotiation,
// framing, embedded object decoding, and API error classification.
type transport func(*http.Request) (*http.Response, error)

func (f transport) RoundTrip(r *http.Request) (*http.Response, error) { return f(r) }

func replay(codecs serializer.CodecFactory, ext string) {
	media := "application/json"
	if ext == ".pb" {
		media = "application/vnd.kubernetes.protobuf"
	}
	compacted := false
	rt := transport(func(req *http.Request) (*http.Response, error) {
		check(req.URL.Path == "/api/v1/namespaces/ns/pods")
		file, code := "list", 200
		content := media
		if compacted {
			file = "relist"
		}
		if req.URL.Query().Get("watch") == "true" {
			check(req.URL.Query().Get("resourceVersion") == "2")
			if !compacted {
				file = "watch"
				if ext == ".pb" {
					content += ";stream=watch"
				}
			} else {
				file = "expired"
				code = 410

			}
		}
		return &http.Response{StatusCode: code, Header: http.Header{"Content-Type": {content}}, Body: io.NopCloser(bytes.NewReader(read(file + ext)))}, nil
	})
	client, err := rest.RESTClientForConfigAndClient(&rest.Config{Host: "https://fixture.invalid", APIPath: "/api", ContentConfig: rest.ContentConfig{GroupVersion: &core.SchemeGroupVersion, NegotiatedSerializer: codecs.WithoutConversion(), AcceptContentTypes: media}}, &http.Client{Transport: rt})
	must(err)
	ctx := context.Background()
	get := func() *rest.Request { return client.Get().Namespace("ns").Resource("pods") }
	var list core.PodList
	must(get().Do(ctx).Into(&list))
	stream, err := get().Param("watch", "true").Param("resourceVersion", list.ResourceVersion).Watch(ctx)
	must(err)
	defer stream.Stop()
	for _, typ := range []string{"MODIFIED", "DELETED"} {
		e := <-stream.ResultChan()
		check(string(e.Type) == typ && e.Object.(*core.Pod).Status.Phase == "Running")
	}
	_, open := <-stream.ResultChan()
	check(!open)
	compacted = true
	_, err = get().Param("watch", "true").Param("resourceVersion", list.ResourceVersion).Watch(ctx)
	check(apierrors.IsResourceExpired(err))
	var fresh core.PodList
	must(get().Do(ctx).Into(&fresh))
	check(fresh.ResourceVersion == "4" && len(fresh.Items) == 0)
	fmt.Println("client-go fixture", ext, "list resume relist OK")
}
