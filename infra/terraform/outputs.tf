output "ipv4" {
  description = "Public IPv4 address of the server"
  value       = hcloud_server.main.ipv4_address
}

output "ipv6" {
  description = "Public IPv6 address of the server"
  value       = hcloud_server.main.ipv6_address
}

output "ssh" {
  description = "SSH command for the admin user"
  value       = "ssh dobriy@${hcloud_server.main.ipv4_address}"
}

output "tunnel" {
  description = "Opens Grafana on localhost:3000, Airflow on localhost:8080 and Prometheus on localhost:9090"
  value       = "ssh -N -L 3000:127.0.0.1:3000 -L 8080:127.0.0.1:8080 -L 9090:127.0.0.1:9090 dobriy@${hcloud_server.main.ipv4_address}"
}

output "data_dir" {
  description = "Directory on the data volume where the stack lives"
  value       = local.data_dir
}
