# orrery COSMOS plugin gem: plugin.txt, generated cmd/tlm and lib/.
# scripts/cosmos_stack.sh builds and loads it.
Gem::Specification.new do |s|
  s.name = 'openc3-cosmos-orrery'
  s.summary = 'orrery spacecraft simulator plugin (generated defs)'
  s.description = <<-EOF
    Fleet targets for the orrery spacecraft simulator (SAT_CHIEF and SAT_DEPUTY).
    codegen/eds2cosmos generates the cmd/tlm definitions from the mission EDS;
    every vehicle uses the same defs and its interface sets the target
    (MAP_TARGET). One gs_tcp TCP link per vehicle carries every CCSDS packet
    the flight software sends.
  EOF
  s.license = 'Apache-2.0'
  s.authors = ['Stephen Ritter']
  s.homepage = 'https://example.invalid/orrery'
  s.platform = Gem::Platform::RUBY
  # VERSION=x.y.z to pin; the default timestamp makes every load an upgrade
  s.version = ENV['VERSION'] || ('0.1.0.' + Time.now.strftime('%Y%m%d%H%M%S'))
  # lib/ holds the command-count protocol plugin.txt references
  s.files = Dir.glob('targets/**/*') + Dir.glob('lib/**/*') + %w(plugin.txt README.md pyproject.toml requirements.txt)
end
