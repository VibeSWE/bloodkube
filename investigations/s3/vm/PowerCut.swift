import Foundation
import Virtualization

// One invocation owns exactly one new guest. No VM discovery or management.
let args = CommandLine.arguments
guard args.count == 5, ["0", "1", "2", "pending", "answered"].contains(args[4]) else { exit(2) }
let cfg = VZVirtualMachineConfiguration()
let loader = VZLinuxBootLoader(kernelURL: URL(fileURLWithPath: args[1]))
let root = try VZDiskImageStorageDeviceAttachment(url: URL(fileURLWithPath: args[2]), readOnly: true)
loader.commandLine = "console=hvc0 quiet panic=0 root=/dev/vda rootwait ro init=/init -- \(args[4])"
cfg.bootLoader = loader
cfg.cpuCount = 2
cfg.memorySize = 512 * 1024 * 1024
cfg.entropyDevices = [VZVirtioEntropyDeviceConfiguration()]
let disk = try VZDiskImageStorageDeviceAttachment(url: URL(fileURLWithPath: args[3]),
    readOnly: false, cachingMode: .uncached, synchronizationMode: .full)
cfg.storageDevices = [VZVirtioBlockDeviceConfiguration(attachment: root),
                      VZVirtioBlockDeviceConfiguration(attachment: disk)]
let serial = VZVirtioConsoleDeviceSerialPortConfiguration()
let input = Pipe()
serial.attachment = VZFileHandleSerialPortAttachment(fileHandleForReading: input.fileHandleForReading,
    fileHandleForWriting: FileHandle.standardOutput)
cfg.serialPorts = [serial]
try cfg.validate()
let vm = VZVirtualMachine(configuration: cfg)
vm.start { result in
    if case .failure(let error) = result { fatalError("boot: \(error)") }
    DispatchQueue.global().async {
        // Only the external controller can issue the abrupt stop.
        let command = readLine()
        DispatchQueue.main.async {
            vm.stop { error in
                if let error = error { fatalError("stop: \(error)") }
                guard command == "cut", vm.state == .stopped else { exit(1) }
                print("VZ-STOPPED")
                exit(0)
            }
        }
    }
}
dispatchMain()
