version 1.1

task hello {
    input {
        File input_file
        String output_name
    }
    command <<< cat ~{input_file} > ~{output_name} >>>
    output {
        File output_file = output_name
    }
    runtime {
        docker: "ubuntu:24.04"
    }
}

workflow hello_workflow {
    input {
        File input_file
    }
    # sep() does not exist in WDL 1.0
    String output_name = sep(".", ["output", "txt"])
    call hello {
        input: input_file = input_file, output_name = output_name
    }
    output {
        File final_output = hello.output_file
    }
}
