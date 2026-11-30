package api

import "net/http"

// Every violation carries `// expect: <rule>` on the line the checker reports.

func (s *Server) handleOne(w http.ResponseWriter, r *http.Request) {
	if err := s.do(); err != nil {
		http.Error(w, "boom", http.StatusInternalServerError) // expect: go-5xx-unlogged
		return
	}
}

func (s *Server) handleTwo(
	w http.ResponseWriter,
	r *http.Request,
) {
	writeJSON(w, http.StatusBadGateway, map[string]string{"error": "upstream"}) // expect: go-5xx-unlogged
}

func (s *Server) handleThree(w http.ResponseWriter, r *http.Request) {
	err := s.do()
	// slog.Error("in a comment does not count")
	msg := "slog.Error in a string does not count"
	_ = msg
	respondError(w, 503, err.Error()) // expect: go-5xx-unlogged
}

func routes(mux *http.ServeMux) {
	mux.HandleFunc("/x", func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusGatewayTimeout) // expect: go-5xx-unlogged
	})
}

func (s *Server) handleFour(w http.ResponseWriter, r *http.Request) {
	log.Printf("in a closure below") // logging in the outer function does not cover a literal
	run(func() {
		http.Error(w, err.Error(), http.StatusServiceUnavailable) // expect: go-5xx-unlogged
	})
}
